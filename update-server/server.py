#!/usr/bin/env python3
"""WinterPlayer 检查更新与设备遥测服务（只用 Python 标准库）。

接口：

    GET  /v1/latest     返回最新版本 JSON：{"version": "2.0.8+120", "url": "...", "downloadUrl": "..."}
    GET  /              健康检查与当前配置
    GET  /dl/<文件名>   下载 APK_DIR 下的安装包
    POST /v1/telemetry  接收客户端冷启动上报的设备硬件/系统/网络信息，按设备唯一标识 UPSERT 写入 SQLite
                        （同一设备不重复插入，仅以最新数据更新并累加 launch_count；不对外暴露查询接口）

配置（环境变量优先，其次同目录 version.json）：

    LATEST_VERSION   要下发的最新版本号，如 2.0.8+120
    RELEASE_URL      下载页地址（可留空）
    DOWNLOAD_URL     APK 直链（留空且 APK_DIR 里能匹配到文件时自动生成）
    APK_DIR          放 APK 的目录（默认 ./apks），供 /dl/<文件名> 下载
    TELEMETRY_DB     遥测 SQLite 数据库路径（默认 ./telemetry.db）
    PUBLIC_URL       对外地址（如 https://update.example.com），留空则用请求的 Host
    HOST / PORT      监听地址，默认 127.0.0.1:8080

用法：

    LATEST_VERSION=2.0.8+120 APK_DIR=./apks python3 server.py
    python3 server.py --list          # 本机查看已记录的设备摘要
    python3 server.py --list --json   # 本机输出完整 JSON 列表
"""
import argparse
import json
import os
import re
import sqlite3
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parent
VERSION_PATTERN = re.compile(r'^\d+\.\d+\.\d+\+\d+$')
APK_PATTERN = re.compile(r'^[A-Za-z0-9._+-]+\.apk$')
MAX_TELEMETRY_BYTES = 64 * 1024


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
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def upsert(self, payload: dict, client_ip: str, user_agent: str) -> str:
        device_key = derive_device_key(payload)
        if not device_key:
            raise ValueError('missing device identifier (androidId / widevineId / installId)')
        now = datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')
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

    def list_devices(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                'SELECT * FROM devices ORDER BY last_seen_at DESC'
            ).fetchall()
        return [dict(row) for row in rows]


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


def make_handler(
    config: dict,
    apk_dir: Path,
    public_url: str,
    port: int,
    telemetry_store: TelemetryStore,
):
    class Handler(BaseHTTPRequestHandler):
        server_version = 'WinterPlayerUpdate/1'

        def log_message(self, format, *args):
            print(f'{self.address_string()} {format % args}', flush=True)

        def send_json(self, body: dict, status: int = 200) -> None:
            payload = json.dumps(body, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(payload)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(payload)

        def base_url(self) -> str:
            if public_url:
                return public_url
            host = self.headers.get('Host') or f'127.0.0.1:{port}'
            proto = self.headers.get('X-Forwarded-Proto') or 'http'
            return f'{proto}://{host}'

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

        def do_GET(self):
            path = urlparse(self.path).path
            if path == '/v1/latest':
                self.send_json(self.latest())
                return
            if path == '/':
                self.send_json({'service': 'winterplayer-update', 'latest': self.latest()})
                return
            if path.startswith('/dl/'):
                name = unquote(path[len('/dl/'):])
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
                return
            self.send_error(404)

        def do_POST(self):
            path = urlparse(self.path).path
            if path != '/v1/telemetry':
                self.send_error(404)
                return
            raw_length = self.headers.get('Content-Length', '').strip()
            try:
                length = int(raw_length)
            except ValueError:
                self.send_json({'error': 'invalid content-length'}, status=400)
                return
            if length <= 0:
                self.send_json({'error': 'empty body'}, status=400)
                return
            if length > MAX_TELEMETRY_BYTES:
                self.send_json({'error': 'payload too large'}, status=413)
                return
            raw = self.rfile.read(length)
            try:
                payload = json.loads(raw.decode('utf-8'))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self.send_json({'error': 'invalid json'}, status=400)
                return
            if not isinstance(payload, dict):
                self.send_json({'error': 'json object required'}, status=400)
                return
            try:
                telemetry_store.upsert(
                    payload,
                    client_ip=self.client_ip(),
                    user_agent=self.headers.get('User-Agent', ''),
                )
            except ValueError as err:
                self.send_json({'error': str(err)}, status=400)
                return
            except sqlite3.Error as err:
                print(f'telemetry db error: {err}', flush=True)
                self.send_json({'error': 'storage error'}, status=500)
                return
            self.send_json({'ok': True}, status=200)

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
    parser = argparse.ArgumentParser(description='WinterPlayer 更新与遥测服务')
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
    print(f'最新版本：{config["version"]}  APK 目录：{apk_dir}  遥测库：{db_path}', flush=True)
    handler = make_handler(config, apk_dir, public_url, port, store)
    try:
        ThreadingHTTPServer((host, port), handler).serve_forever()
    finally:
        store.close()


if __name__ == '__main__':
    main()
