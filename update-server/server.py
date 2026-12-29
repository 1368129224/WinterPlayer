#!/usr/bin/env python3
"""WinterPlayer 检查更新、设备遥测与公告管理服务（只用 Python 标准库）。

公开接口：

    GET  /v1/latest        返回最新版本 JSON
    GET  /v1/announcement  返回当前生效公告 JSON（无生效公告时返回 {"active": false}）
    GET  /                 健康检查与当前配置
    GET  /dl/<文件名>      下载 APK_DIR 下的安装包
    POST /v1/telemetry     接收客户端冷启动上报的设备硬件/系统/网络信息（按设备唯一标识 UPSERT）

管理后台（需配置环境变量 ADMIN_PASSWORD）：

    GET    /admin                              Web 管理控制台（遥测浏览、公告发送/管理）
    POST   /api/admin/login                    密码登录，下发 HttpOnly 会话 Cookie
    POST   /api/admin/logout                   退出登录
    GET    /api/admin/overview                 统计摘要、更新配置与当前生效公告
    GET    /api/admin/devices?q=<关键词>       查询设备遥测列表
    DELETE /api/admin/devices/<device_key>     删除单台设备记录
    GET    /api/admin/announcements            获取全部公告列表
    POST   /api/admin/announcements            新建或更新公告
    POST   /api/admin/announcements/<id>/toggle  启用或停用指定公告
    DELETE /api/admin/announcements/<id>       删除指定公告

配置（环境变量优先，其次同目录 version.json）：

    LATEST_VERSION   要下发的最新版本号，如 2.0.8+120
    RELEASE_URL      下载页地址（可留空）
    DOWNLOAD_URL     APK 直链（留空且 APK_DIR 里能匹配到文件时自动生成）
    APK_DIR          放 APK 的目录（默认 ./apks），供 /dl/<文件名> 下载
    TELEMETRY_DB     SQLite 数据库路径（默认 ./telemetry.db，存 devices 与 announcements）
    ADMIN_PASSWORD   管理后台密码（留空则禁用 /api/admin/* 写读接口）
    PUBLIC_URL       对外地址（如 https://update.example.com），留空则用请求的 Host
    HOST / PORT      监听地址，默认 127.0.0.1:8080

用法：

    LATEST_VERSION=2.0.8+120 ADMIN_PASSWORD=secret python3 server.py
    python3 server.py --list          # 本机查看已记录的设备摘要
    python3 server.py --list --json   # 本机输出完整 JSON 列表
"""
import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from datetime import UTC, datetime, timedelta
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

ROOT = Path(__file__).resolve().parent
ADMIN_HTML_PATH = ROOT / 'admin.html'
VERSION_PATTERN = re.compile(r'^\d+\.\d+\.\d+\+\d+$')
APK_PATTERN = re.compile(r'^[A-Za-z0-9._+-]+\.apk$')
ANNOUNCEMENT_ID_PATTERN = re.compile(r'^[A-Za-z0-9._-]{1,64}$')
MAX_TELEMETRY_BYTES = 64 * 1024
MAX_ADMIN_BODY_BYTES = 64 * 1024
SESSION_COOKIE_NAME = 'wp_admin'
SESSION_TTL_SECONDS = 24 * 3600
LOGIN_MAX_FAILURES = 5
LOGIN_LOCK_SECONDS = 60


def _clean_str(value, max_len: int = 512) -> str:
    if not isinstance(value, str):
        return ''
    return value.strip()[:max_len]


def _clean_int(value, default: int = 0) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return default


def _clean_bool(value) -> int:
    return 1 if bool(value) else 0


def _clean_abis(value) -> str:
    if isinstance(value, list):
        items = [s.strip() for s in value if isinstance(s, str) and s.strip()]
        return ','.join(items)[:256]
    if isinstance(value, str):
        return value.strip()[:256]
    return ''


def _clean_url(value) -> str:
    raw = _clean_str(value, 1024)
    if not raw:
        return ''
    parsed = urlparse(raw)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        raise ValueError('链接必须是有效的 http:// 或 https:// 地址')
    return raw


def _utc_now() -> str:
    return datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')


def derive_device_key(payload: dict) -> str:
    """按优先级派生跨重装稳定的设备唯一标识。"""
    android_id = _clean_str(payload.get('androidId'), 128).lower()
    if android_id and set(android_id) != {'0'}:
        return f'android:{android_id}'
    widevine_id = _clean_str(payload.get('widevineId'), 128).lower()
    if widevine_id:
        return f'widevine:{widevine_id}'
    install_id = _clean_str(payload.get('installId'), 128).lower()
    if install_id:
        return f'install:{install_id}'
    return ''


def _format_announcement(row: sqlite3.Row | dict) -> dict:
    return {
        'id': row['id'],
        'title': row['title'],
        'content': row['content'],
        'linkUrl': row['link_url'],
        'linkLabel': row['link_label'],
        'showOnce': bool(row['show_once']),
        'blocking': bool(row['blocking']),
        'enabled': bool(row['enabled']),
        'createdAt': row['created_at'],
        'updatedAt': row['updated_at'],
    }


def _public_announcement(row: dict | None) -> dict:
    if not row or not row.get('enabled'):
        return {'active': False}
    return {
        'active': True,
        'id': row['id'],
        'title': row['title'],
        'content': row['content'],
        'linkUrl': row['linkUrl'],
        'linkLabel': row['linkLabel'],
        'showOnce': row['showOnce'],
        'blocking': row['blocking'],
        'updatedAt': row['updatedAt'],
    }


class AdminAuth:
    """基于 HMAC-SHA256 会话 Cookie / Bearer Token 的后台认证与失败限流。"""

    def __init__(self, password: str) -> None:
        self.password = password.strip()
        self._secret = secrets.token_bytes(32)
        self._lock = threading.Lock()
        self._failures: dict[str, tuple[int, float]] = {}

    @property
    def configured(self) -> bool:
        return bool(self.password)

    def check_rate_limit(self, ip: str) -> int:
        now = time.monotonic()
        with self._lock:
            entry = self._failures.get(ip)
            if not entry:
                return 0
            count, until = entry
            if count >= LOGIN_MAX_FAILURES and now < until:
                return max(1, int(until - now))
            if now >= until:
                self._failures.pop(ip, None)
            return 0

    def verify_password(self, ip: str, candidate: str) -> bool:
        if not self.configured:
            return False
        ok = hmac.compare_digest(candidate, self.password)
        now = time.monotonic()
        with self._lock:
            if ok:
                self._failures.pop(ip, None)
                return True
            count, _ = self._failures.get(ip, (0, 0.0))
            count += 1
            until = now + LOGIN_LOCK_SECONDS if count >= LOGIN_MAX_FAILURES else now + 300
            self._failures[ip] = (count, until)
            return False

    def issue_token(self) -> str:
        exp = str(int(time.time()) + SESSION_TTL_SECONDS)
        sig = hmac.new(self._secret, exp.encode('ascii'), hashlib.sha256).hexdigest()
        return f'{exp}.{sig}'

    def verify_token(self, token: str) -> bool:
        if not self.configured or '.' not in token:
            return False
        exp_str, sig = token.split('.', 1)
        if not exp_str.isdigit():
            return False
        if int(exp_str) < int(time.time()):
            return False
        expected = hmac.new(self._secret, exp_str.encode('ascii'), hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, expected)

    def authorize_headers(self, headers) -> bool:
        if not self.configured:
            return False
        auth_header = (headers.get('Authorization') or '').strip()
        if auth_header.startswith('Bearer '):
            bearer = auth_header[len('Bearer '):].strip()
            if bearer and hmac.compare_digest(bearer, self.password):
                return True
        raw_cookie = headers.get('Cookie') or ''
        if not raw_cookie:
            return False
        jar = SimpleCookie()
        try:
            jar.load(raw_cookie)
        except Exception:
            return False
        morsel = jar.get(SESSION_COOKIE_NAME)
        return bool(morsel and self.verify_token(morsel.value))


class TelemetryStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute('PRAGMA journal_mode=WAL')
            self._conn.execute('PRAGMA busy_timeout=5000')
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS devices (
                    device_key TEXT PRIMARY KEY,
                    android_id TEXT NOT NULL DEFAULT '',
                    widevine_id TEXT NOT NULL DEFAULT '',
                    install_id TEXT NOT NULL DEFAULT '',
                    manufacturer TEXT NOT NULL DEFAULT '',
                    brand TEXT NOT NULL DEFAULT '',
                    model TEXT NOT NULL DEFAULT '',
                    device TEXT NOT NULL DEFAULT '',
                    product TEXT NOT NULL DEFAULT '',
                    hardware TEXT NOT NULL DEFAULT '',
                    board TEXT NOT NULL DEFAULT '',
                    soc_manufacturer TEXT NOT NULL DEFAULT '',
                    soc_model TEXT NOT NULL DEFAULT '',
                    supported_abis TEXT NOT NULL DEFAULT '',
                    cpu_cores INTEGER NOT NULL DEFAULT 0,
                    total_ram_bytes INTEGER NOT NULL DEFAULT 0,
                    avail_ram_bytes INTEGER NOT NULL DEFAULT 0,
                    total_storage_bytes INTEGER NOT NULL DEFAULT 0,
                    avail_storage_bytes INTEGER NOT NULL DEFAULT 0,
                    screen_width_px INTEGER NOT NULL DEFAULT 0,
                    screen_height_px INTEGER NOT NULL DEFAULT 0,
                    density_dpi INTEGER NOT NULL DEFAULT 0,
                    refresh_rate_hz INTEGER NOT NULL DEFAULT 0,
                    is_tv INTEGER NOT NULL DEFAULT 0,
                    is_emulator INTEGER NOT NULL DEFAULT 0,
                    os_version TEXT NOT NULL DEFAULT '',
                    sdk_int INTEGER NOT NULL DEFAULT 0,
                    security_patch TEXT NOT NULL DEFAULT '',
                    build_display TEXT NOT NULL DEFAULT '',
                    build_fingerprint TEXT NOT NULL DEFAULT '',
                    app_version TEXT NOT NULL DEFAULT '',
                    package_name TEXT NOT NULL DEFAULT '',
                    installer_package TEXT NOT NULL DEFAULT '',
                    locale TEXT NOT NULL DEFAULT '',
                    timezone TEXT NOT NULL DEFAULT '',
                    network_type TEXT NOT NULL DEFAULT '',
                    carrier_name TEXT NOT NULL DEFAULT '',
                    battery_level INTEGER NOT NULL DEFAULT -1,
                    is_charging INTEGER NOT NULL DEFAULT 0,
                    client_ip TEXT NOT NULL DEFAULT '',
                    user_agent TEXT NOT NULL DEFAULT '',
                    launch_count INTEGER NOT NULL DEFAULT 1,
                    first_seen_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    raw_json TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS announcements (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL DEFAULT '',
                    link_url TEXT NOT NULL DEFAULT '',
                    link_label TEXT NOT NULL DEFAULT '',
                    show_once INTEGER NOT NULL DEFAULT 1,
                    blocking INTEGER NOT NULL DEFAULT 0,
                    enabled INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def upsert(self, payload: dict, client_ip: str, user_agent: str) -> str:
        device_key = derive_device_key(payload)
        if not device_key:
            raise ValueError('missing device identifier (androidId / widevineId / installId)')
        now = _utc_now()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO devices (
                    device_key, android_id, widevine_id, install_id,
                    manufacturer, brand, model, device, product, hardware, board,
                    soc_manufacturer, soc_model, supported_abis, cpu_cores,
                    total_ram_bytes, avail_ram_bytes, total_storage_bytes, avail_storage_bytes,
                    screen_width_px, screen_height_px, density_dpi, refresh_rate_hz,
                    is_tv, is_emulator,
                    os_version, sdk_int, security_patch, build_display, build_fingerprint,
                    app_version, package_name, installer_package, locale, timezone,
                    network_type, carrier_name, battery_level, is_charging,
                    client_ip, user_agent, launch_count, first_seen_at, last_seen_at, raw_json
                ) VALUES (
                    ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, 1, ?, ?, ?
                )
                ON CONFLICT(device_key) DO UPDATE SET
                    android_id = excluded.android_id,
                    widevine_id = excluded.widevine_id,
                    install_id = excluded.install_id,
                    manufacturer = excluded.manufacturer,
                    brand = excluded.brand,
                    model = excluded.model,
                    device = excluded.device,
                    product = excluded.product,
                    hardware = excluded.hardware,
                    board = excluded.board,
                    soc_manufacturer = excluded.soc_manufacturer,
                    soc_model = excluded.soc_model,
                    supported_abis = excluded.supported_abis,
                    cpu_cores = excluded.cpu_cores,
                    total_ram_bytes = excluded.total_ram_bytes,
                    avail_ram_bytes = excluded.avail_ram_bytes,
                    total_storage_bytes = excluded.total_storage_bytes,
                    avail_storage_bytes = excluded.avail_storage_bytes,
                    screen_width_px = excluded.screen_width_px,
                    screen_height_px = excluded.screen_height_px,
                    density_dpi = excluded.density_dpi,
                    refresh_rate_hz = excluded.refresh_rate_hz,
                    is_tv = excluded.is_tv,
                    is_emulator = excluded.is_emulator,
                    os_version = excluded.os_version,
                    sdk_int = excluded.sdk_int,
                    security_patch = excluded.security_patch,
                    build_display = excluded.build_display,
                    build_fingerprint = excluded.build_fingerprint,
                    app_version = excluded.app_version,
                    package_name = excluded.package_name,
                    installer_package = excluded.installer_package,
                    locale = excluded.locale,
                    timezone = excluded.timezone,
                    network_type = excluded.network_type,
                    carrier_name = excluded.carrier_name,
                    battery_level = excluded.battery_level,
                    is_charging = excluded.is_charging,
                    client_ip = excluded.client_ip,
                    user_agent = excluded.user_agent,
                    launch_count = devices.launch_count + 1,
                    last_seen_at = excluded.last_seen_at,
                    raw_json = excluded.raw_json
                """,
                (
                    device_key,
                    _clean_str(payload.get('androidId'), 128),
                    _clean_str(payload.get('widevineId'), 128),
                    _clean_str(payload.get('installId'), 128),
                    _clean_str(payload.get('manufacturer'), 128),
                    _clean_str(payload.get('brand'), 128),
                    _clean_str(payload.get('model'), 128),
                    _clean_str(payload.get('device'), 128),
                    _clean_str(payload.get('product'), 128),
                    _clean_str(payload.get('hardware'), 128),
                    _clean_str(payload.get('board'), 128),
                    _clean_str(payload.get('socManufacturer'), 128),
                    _clean_str(payload.get('socModel'), 128),
                    _clean_abis(payload.get('supportedAbis')),
                    _clean_int(payload.get('cpuCores'), 0),
                    _clean_int(payload.get('totalRamBytes'), 0),
                    _clean_int(payload.get('availRamBytes'), 0),
                    _clean_int(payload.get('totalStorageBytes'), 0),
                    _clean_int(payload.get('availStorageBytes'), 0),
                    _clean_int(payload.get('screenWidthPx'), 0),
                    _clean_int(payload.get('screenHeightPx'), 0),
                    _clean_int(payload.get('densityDpi'), 0),
                    _clean_int(payload.get('refreshRateHz'), 0),
                    _clean_bool(payload.get('isTv')),
                    _clean_bool(payload.get('isEmulator')),
                    _clean_str(payload.get('osVersion'), 64),
                    _clean_int(payload.get('sdkInt'), 0),
                    _clean_str(payload.get('securityPatch'), 64),
                    _clean_str(payload.get('buildDisplay'), 256),
                    _clean_str(payload.get('buildFingerprint'), 512),
                    _clean_str(payload.get('appVersion'), 64),
                    _clean_str(payload.get('packageName'), 128),
                    _clean_str(payload.get('installerPackage'), 128),
                    _clean_str(payload.get('locale'), 64),
                    _clean_str(payload.get('timezone'), 64),
                    _clean_str(payload.get('networkType'), 32),
                    _clean_str(payload.get('carrierName'), 128),
                    _clean_int(payload.get('batteryLevel'), -1),
                    _clean_bool(payload.get('isCharging')),
                    _clean_str(client_ip, 128),
                    _clean_str(user_agent, 256),
                    now,
                    now,
                    json.dumps(payload, ensure_ascii=False, separators=(',', ':')),
                ),
            )
            self._conn.commit()
        return device_key

    def list_devices(self, query: str = '') -> list[dict]:
        q = query.strip().lower()
        with self._lock:
            rows = self._conn.execute(
                'SELECT * FROM devices ORDER BY last_seen_at DESC'
            ).fetchall()
        items = [dict(row) for row in rows]
        if not q:
            return items
        fields = (
            'device_key', 'android_id', 'widevine_id', 'install_id',
            'manufacturer', 'brand', 'model', 'device', 'soc_model',
            'os_version', 'app_version', 'carrier_name', 'network_type',
            'client_ip', 'build_fingerprint',
        )
        return [
            item for item in items
            if any(q in str(item.get(f, '')).lower() for f in fields)
        ]

    def delete_device(self, device_key: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                'DELETE FROM devices WHERE device_key = ?',
                (device_key,),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def device_summary(self) -> dict:
        cutoff = (datetime.now(UTC) - timedelta(hours=24)).strftime('%Y-%m-%dT%H:%M:%SZ')
        with self._lock:
            row = self._conn.execute(
                """
                SELECT
                    COUNT(*) AS total_devices,
                    COALESCE(SUM(launch_count), 0) AS total_launches,
                    SUM(CASE WHEN last_seen_at >= ? THEN 1 ELSE 0 END) AS active_24h
                FROM devices
                """,
                (cutoff,),
            ).fetchone()
        return {
            'totalDevices': int(row['total_devices'] or 0),
            'totalLaunches': int(row['total_launches'] or 0),
            'active24h': int(row['active_24h'] or 0),
        }

    def get_active_announcement(self) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM announcements
                WHERE enabled = 1
                ORDER BY updated_at DESC
                LIMIT 1
                """
            ).fetchone()
        return _format_announcement(row) if row else None

    def list_announcements(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                'SELECT * FROM announcements ORDER BY enabled DESC, updated_at DESC'
            ).fetchall()
        return [_format_announcement(row) for row in rows]

    def save_announcement(self, data: dict) -> dict:
        content = _clean_str(data.get('content'), 4000)
        if not content:
            raise ValueError('公告内容不能为空')
        title = _clean_str(data.get('title'), 120) or '公告'
        link_url = _clean_url(data.get('linkUrl'))
        link_label = _clean_str(data.get('linkLabel'), 40)
        show_once = _clean_bool(data.get('showOnce', True))
        blocking = _clean_bool(data.get('blocking', False))
        enabled = _clean_bool(data.get('enabled', True))
        raw_id = _clean_str(data.get('id'), 64)
        if raw_id:
            if not ANNOUNCEMENT_ID_PATTERN.match(raw_id):
                raise ValueError('公告 ID 格式无效（仅允许字母、数字、._-）')
            ann_id = raw_id
        else:
            stamp = datetime.now(UTC).strftime('%Y%m%d%H%M%S')
            ann_id = f'ann-{stamp}-{secrets.token_hex(2)}'
        now = _utc_now()
        with self._lock:
            if enabled:
                self._conn.execute(
                    'UPDATE announcements SET enabled = 0 WHERE id != ?',
                    (ann_id,),
                )
            self._conn.execute(
                """
                INSERT INTO announcements (
                    id, title, content, link_url, link_label,
                    show_once, blocking, enabled, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title = excluded.title,
                    content = excluded.content,
                    link_url = excluded.link_url,
                    link_label = excluded.link_label,
                    show_once = excluded.show_once,
                    blocking = excluded.blocking,
                    enabled = excluded.enabled,
                    updated_at = excluded.updated_at
                """,
                (
                    ann_id, title, content, link_url, link_label,
                    show_once, blocking, enabled, now, now,
                ),
            )
            self._conn.commit()
            row = self._conn.execute(
                'SELECT * FROM announcements WHERE id = ?',
                (ann_id,),
            ).fetchone()
        return _format_announcement(row)

    def set_announcement_enabled(self, ann_id: str, enabled: bool) -> dict | None:
        now = _utc_now()
        with self._lock:
            exists = self._conn.execute(
                'SELECT id FROM announcements WHERE id = ?',
                (ann_id,),
            ).fetchone()
            if not exists:
                return None
            if enabled:
                self._conn.execute(
                    'UPDATE announcements SET enabled = 0 WHERE id != ?',
                    (ann_id,),
                )
            self._conn.execute(
                'UPDATE announcements SET enabled = ?, updated_at = ? WHERE id = ?',
                (1 if enabled else 0, now, ann_id),
            )
            self._conn.commit()
            row = self._conn.execute(
                'SELECT * FROM announcements WHERE id = ?',
                (ann_id,),
            ).fetchone()
        return _format_announcement(row) if row else None

    def delete_announcement(self, ann_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                'DELETE FROM announcements WHERE id = ?',
                (ann_id,),
            )
            self._conn.commit()
            return cur.rowcount > 0


def load_config() -> dict:
    config = {
        'version': os.environ.get('LATEST_VERSION', '').strip(),
        'url': os.environ.get('RELEASE_URL', '').strip(),
        'downloadUrl': os.environ.get('DOWNLOAD_URL', '').strip(),
    }
    file = ROOT / 'version.json'
    if file.is_file():
        try:
            stored = json.loads(file.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError):
            stored = {}
        if isinstance(stored, dict):
            for key in config:
                if not config[key] and isinstance(stored.get(key), str):
                    config[key] = stored[key].strip()
    if not config['version']:
        raise SystemExit('缺少最新版本号：请设置 LATEST_VERSION 或写入 version.json')
    if not VERSION_PATTERN.match(config['version']):
        raise SystemExit(f'版本号格式应为 X.Y.Z+N，当前为 {config["version"]!r}')
    return config


def resolve_apk_dir() -> Path:
    return Path(os.environ.get('APK_DIR', str(ROOT / 'apks'))).resolve()


def resolve_telemetry_db() -> Path:
    return Path(os.environ.get('TELEMETRY_DB', str(ROOT / 'telemetry.db'))).resolve()


def find_apk(apk_dir: Path, version: str) -> str:
    """在 APK_DIR 里找与当前版本匹配的 arm64 APK（优先 arm64-v8a）。"""
    if not apk_dir.is_dir():
        return ''
    candidates = [
        item.name
        for item in apk_dir.iterdir()
        if item.is_file() and APK_PATTERN.match(item.name) and version in item.name
    ]
    if not candidates:
        return ''
    for name in candidates:
        if 'arm64-v8a' in name:
            return name
    return sorted(candidates)[0]


def list_apks(apk_dir: Path) -> list[dict]:
    if not apk_dir.is_dir():
        return []
    files = []
    for item in sorted(apk_dir.iterdir(), key=lambda p: p.name):
        if item.is_file() and APK_PATTERN.match(item.name):
            stat = item.stat()
            files.append({
                'name': item.name,
                'size': stat.st_size,
                'modifiedAt': datetime.fromtimestamp(stat.st_mtime, UTC).strftime('%Y-%m-%dT%H:%M:%SZ'),
            })
    return files


def make_handler(
    config: dict,
    apk_dir: Path,
    public_url: str,
    port: int,
    telemetry_store: TelemetryStore,
    admin_password: str = '',
):
    auth = AdminAuth(admin_password)

    class Handler(BaseHTTPRequestHandler):
        server_version = 'WinterPlayerUpdate/2'

        def log_message(self, format, *args):
            print(f'{self.address_string()} {format % args}', flush=True)

        def send_json(self, body: dict, status: int = 200, extra_headers: dict | None = None) -> None:
            payload = json.dumps(body, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(payload)))
            self.send_header('Cache-Control', 'no-store')
            if extra_headers:
                for key, val in extra_headers.items():
                    self.send_header(key, val)
            self.end_headers()
            self.wfile.write(payload)

        def send_html(self, html_bytes: bytes, status: int = 200) -> None:
            self.send_response(status)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(html_bytes)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(html_bytes)

        def read_json_body(self, max_bytes: int) -> tuple[dict | None, int, str]:
            raw_length = self.headers.get('Content-Length', '').strip()
            try:
                length = int(raw_length)
            except ValueError:
                return None, 400, 'invalid content-length'
            if length <= 0:
                return None, 400, 'empty body'
            if length > max_bytes:
                return None, 413, 'payload too large'
            raw = self.rfile.read(length)
            try:
                payload = json.loads(raw.decode('utf-8'))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return None, 400, 'invalid json'
            if not isinstance(payload, dict):
                return None, 400, 'json object required'
            return payload, 200, ''

        def base_url(self) -> str:
            if public_url:
                return public_url
            host = self.headers.get('Host') or f'127.0.0.1:{port}'
            proto = self.headers.get('X-Forwarded-Proto') or 'http'
            return f'{proto}://{host}'

        def is_https(self) -> bool:
            if public_url.startswith('https://'):
                return True
            return (self.headers.get('X-Forwarded-Proto') or '').lower() == 'https'

        def client_ip(self) -> str:
            xff = self.headers.get('X-Forwarded-For', '').strip()
            if xff:
                first = xff.split(',', 1)[0].strip()
                if first:
                    return first
            real_ip = self.headers.get('X-Real-IP', '').strip()
            if real_ip:
                return real_ip
            return self.client_address[0] if self.client_address else ''

        def latest(self) -> dict:
            body = {'version': config['version']}
            if config['url']:
                body['url'] = config['url']
            download = config['downloadUrl']
            if not download:
                apk = find_apk(apk_dir, config['version'])
                if apk:
                    download = f'{self.base_url()}/dl/{apk}'
            if download:
                body['downloadUrl'] = download
            return body

        def require_admin(self) -> bool:
            if not auth.configured:
                self.send_json({'error': '未配置 ADMIN_PASSWORD，管理后台已禁用'}, status=503)
                return False
            if not auth.authorize_headers(self.headers):
                self.send_json({'error': 'unauthorized'}, status=401)
                return False
            return True

        def _serve_apk(self, name: str) -> None:
            if not APK_PATTERN.match(name):
                self.send_error(404)
                return
            file = (apk_dir / name).resolve()
            if file.parent != apk_dir or not file.is_file():
                self.send_error(404)
                return
            size = file.stat().st_size
            self.send_response(200)
            self.send_header('Content-Type', 'application/vnd.android.package-archive')
            self.send_header('Content-Length', str(size))
            self.send_header('Content-Disposition', f'attachment; filename="{name}"')
            self.end_headers()
            with file.open('rb') as handle:
                while chunk := handle.read(1 << 20):
                    self.wfile.write(chunk)

        def _handle_admin_get(self, path: str, query_str: str) -> None:
            if path == '/api/admin/me':
                if not auth.configured:
                    self.send_json({'configured': False, 'authenticated': False})
                    return
                self.send_json({
                    'configured': True,
                    'authenticated': auth.authorize_headers(self.headers),
                })
                return
            if not self.require_admin():
                return
            if path == '/api/admin/overview':
                active = telemetry_store.get_active_announcement()
                self.send_json({
                    'summary': telemetry_store.device_summary(),
                    'latest': self.latest(),
                    'publicAnnouncement': _public_announcement(active),
                    'activeAnnouncement': active,
                    'apks': list_apks(apk_dir),
                })
                return
            if path == '/api/admin/devices':
                params = parse_qs(query_str)
                keyword = (params.get('q') or [''])[0]
                self.send_json({'items': telemetry_store.list_devices(keyword)})
                return
            if path == '/api/admin/announcements':
                self.send_json({'items': telemetry_store.list_announcements()})
                return
            self.send_json({'error': 'not found'}, status=404)

        def _handle_admin_post(self, path: str) -> None:
            if path == '/api/admin/login':
                if not auth.configured:
                    self.send_json({'error': '未配置 ADMIN_PASSWORD，管理后台已禁用'}, status=503)
                    return
                ip = self.client_ip()
                wait = auth.check_rate_limit(ip)
                if wait > 0:
                    self.send_json({'error': f'登录失败过多，请 {wait} 秒后再试'}, status=429)
                    return
                payload, code, err = self.read_json_body(4096)
                if payload is None:
                    self.send_json({'error': err}, status=code)
                    return
                candidate = str(payload.get('password', ''))
                if not auth.verify_password(ip, candidate):
                    self.send_json({'error': '密码错误'}, status=401)
                    return
                token = auth.issue_token()
                cookie = (
                    f'{SESSION_COOKIE_NAME}={token}; HttpOnly; SameSite=Strict; '
                    f'Path=/; Max-Age={SESSION_TTL_SECONDS}'
                )
                if self.is_https():
                    cookie += '; Secure'
                self.send_json({'ok': True}, status=200, extra_headers={'Set-Cookie': cookie})
                return
            if path == '/api/admin/logout':
                cookie = f'{SESSION_COOKIE_NAME}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0'
                if self.is_https():
                    cookie += '; Secure'
                self.send_json({'ok': True}, status=200, extra_headers={'Set-Cookie': cookie})
                return
            if not self.require_admin():
                return
            if path == '/api/admin/announcements':
                payload, code, err = self.read_json_body(MAX_ADMIN_BODY_BYTES)
                if payload is None:
                    self.send_json({'error': err}, status=code)
                    return
                try:
                    saved = telemetry_store.save_announcement(payload)
                except ValueError as exc:
                    self.send_json({'error': str(exc)}, status=400)
                    return
                self.send_json({'ok': True, 'item': saved})
                return
            prefix = '/api/admin/announcements/'
            if path.startswith(prefix) and path.endswith('/toggle'):
                ann_id = unquote(path[len(prefix):-len('/toggle')])
                payload, code, err = self.read_json_body(4096)
                if payload is None:
                    self.send_json({'error': err}, status=code)
                    return
                updated = telemetry_store.set_announcement_enabled(ann_id, bool(payload.get('enabled')))
                if updated is None:
                    self.send_json({'error': '公告不存在'}, status=404)
                    return
                self.send_json({'ok': True, 'item': updated})
                return
            self.send_json({'error': 'not found'}, status=404)

        def _handle_admin_delete(self, path: str) -> None:
            if not self.require_admin():
                return
            dev_prefix = '/api/admin/devices/'
            if path.startswith(dev_prefix):
                key = unquote(path[len(dev_prefix):])
                if not key or not telemetry_store.delete_device(key):
                    self.send_json({'error': '设备记录不存在'}, status=404)
                    return
                self.send_json({'ok': True})
                return
            ann_prefix = '/api/admin/announcements/'
            if path.startswith(ann_prefix):
                ann_id = unquote(path[len(ann_prefix):])
                if not ann_id or not telemetry_store.delete_announcement(ann_id):
                    self.send_json({'error': '公告不存在'}, status=404)
                    return
                self.send_json({'ok': True})
                return
            self.send_json({'error': 'not found'}, status=404)

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path
            if path == '/v1/latest':
                self.send_json(self.latest())
                return
            if path == '/v1/announcement':
                active = telemetry_store.get_active_announcement()
                self.send_json(_public_announcement(active))
                return
            if path == '/':
                self.send_json({'service': 'winterplayer-update', 'latest': self.latest()})
                return
            if path in ('/admin', '/admin/'):
                if not ADMIN_HTML_PATH.is_file():
                    self.send_error(404)
                    return
                self.send_html(ADMIN_HTML_PATH.read_bytes())
                return
            if path.startswith('/api/admin/'):
                self._handle_admin_get(path, parsed.query)
                return
            if path.startswith('/dl/'):
                self._serve_apk(unquote(path[len('/dl/'):]))
                return
            self.send_error(404)

        def do_POST(self):
            path = urlparse(self.path).path
            if path.startswith('/api/admin/'):
                self._handle_admin_post(path)
                return
            if path != '/v1/telemetry':
                self.send_error(404)
                return
            payload, code, err = self.read_json_body(MAX_TELEMETRY_BYTES)
            if payload is None:
                self.send_json({'error': err}, status=code)
                return
            try:
                telemetry_store.upsert(
                    payload,
                    client_ip=self.client_ip(),
                    user_agent=self.headers.get('User-Agent', ''),
                )
            except ValueError as exc:
                self.send_json({'error': str(exc)}, status=400)
                return
            except sqlite3.Error as exc:
                print(f'telemetry db error: {exc}', flush=True)
                self.send_json({'error': 'storage error'}, status=500)
                return
            self.send_json({'ok': True}, status=200)

        def do_DELETE(self):
            path = urlparse(self.path).path
            if path.startswith('/api/admin/'):
                self._handle_admin_delete(path)
                return
            self.send_error(404)

        def do_HEAD(self):
            path = urlparse(self.path).path
            if path == '/v1/latest':
                payload = json.dumps(self.latest(), ensure_ascii=False).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                return
            self.send_error(404)

    return Handler


def cli_list(db_path: Path, as_json: bool) -> None:
    store = TelemetryStore(db_path)
    try:
        rows = store.list_devices()
    finally:
        store.close()
    if as_json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return
    if not rows:
        print('(no devices recorded)')
        return
    print(f'共 {len(rows)} 台设备：')
    for r in rows:
        print(
            f"- {r['device_key']} | {r['brand']} {r['model']} ({r['device']}) | "
            f"Android {r['os_version']} (API {r['sdk_int']}) | app={r['app_version']} | "
            f"net={r['network_type']} | ip={r['client_ip']} | launches={r['launch_count']} | "
            f"last={r['last_seen_at']}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description='WinterPlayer 更新、遥测与公告服务')
    parser.add_argument('--list', action='store_true', help='查看本机 SQLite 中已记录的设备')
    parser.add_argument('--json', action='store_true', help='与 --list 合用，输出完整 JSON')
    args = parser.parse_args()

    db_path = resolve_telemetry_db()
    if args.list:
        cli_list(db_path, args.json)
        return

    config = load_config()
    apk_dir = resolve_apk_dir()
    public_url = os.environ.get('PUBLIC_URL', '').strip().rstrip('/')
    admin_password = os.environ.get('ADMIN_PASSWORD', '').strip()
    host = os.environ.get('HOST', '127.0.0.1')
    raw_port = os.environ.get('PORT', '8080').strip()
    try:
        port = int(raw_port)
    except ValueError as err:
        raise SystemExit(f'PORT 必须是整数，当前为 {raw_port!r}') from err
    store = TelemetryStore(db_path)

    if not config['url'] and not config['downloadUrl'] and not find_apk(apk_dir, config['version']):
        print('警告：url、downloadUrl 都未配置，APK 目录也没有匹配当前版本的文件，客户端会拒绝这次更新结果。', flush=True)
    print(f'更新服务已启动：http://{host}:{port}', flush=True)
    print(
        f'最新版本：{config["version"]}  APK 目录：{apk_dir}  数据库：{db_path}  '
        f'后台：{"已启用 /admin" if admin_password else "未启用（请设 ADMIN_PASSWORD）"}',
        flush=True,
    )
    handler = make_handler(config, apk_dir, public_url, port, store, admin_password=admin_password)
    try:
        ThreadingHTTPServer((host, port), handler).serve_forever()
    finally:
        store.close()


if __name__ == '__main__':
    main()
