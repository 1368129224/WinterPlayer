#!/usr/bin/env python3
"""WinterPlayer 检查更新服务（最简实现，只用标准库）。

客户端（native/core/app_update.go）启动时请求：

    GET {UPDATE_SERVER_URL}/v1/latest

期望 200 + JSON：

    {"version": "2.0.8+120", "url": "https://...", "downloadUrl": "https://..."}

- version 必须是 `X.Y.Z+N` 形式，且大于客户端当前版本才会提示更新；
- url 与 downloadUrl 至少给一个（url 用于“打开下载页”，downloadUrl 是直链 APK）；
- 本服务只读，不收集任何客户端信息。

配置（环境变量优先，其次同目录 version.json，再其次内置默认值）：

    LATEST_VERSION   要下发的最新版本号，如 2.0.8+120
    RELEASE_URL      下载页地址（可留空）
    DOWNLOAD_URL     APK 直链（留空且 APK_DIR 里能匹配到文件时自动生成）
    APK_DIR          放 APK 的目录（默认 ./apks），供 /dl/<文件名> 下载
    PUBLIC_URL       对外地址（如 https://update.example.com），留空则用请求的 Host
    HOST / PORT      监听地址，默认 127.0.0.1:8080（对外请用反向代理，或设 HOST=0.0.0.0）

用法：

    LATEST_VERSION=2.0.8+120 APK_DIR=./apks python3 server.py
    curl http://127.0.0.1:8080/v1/latest
"""
import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parent
VERSION_PATTERN = re.compile(r'^\d+\.\d+\.\d+\+\d+$')
APK_PATTERN = re.compile(r'^[A-Za-z0-9._+-]+\.apk$')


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


CONFIG = load_config()
APK_DIR = Path(os.environ.get('APK_DIR', str(ROOT / 'apks'))).resolve()
PUBLIC_URL = os.environ.get('PUBLIC_URL', '').strip().rstrip('/')
HOST = os.environ.get('HOST', '127.0.0.1')
PORT = int(os.environ.get('PORT', '8080'))


def find_apk() -> str:
    """在 APK_DIR 里找与当前版本匹配的 arm64 APK（优先 arm64-v8a）。"""
    if not APK_DIR.is_dir():
        return ''
    candidates = [
        item.name
        for item in APK_DIR.iterdir()
        if item.is_file() and APK_PATTERN.match(item.name) and CONFIG['version'] in item.name
    ]
    if not candidates:
        return ''
    for name in candidates:
        if 'arm64-v8a' in name:
            return name
    return sorted(candidates)[0]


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
        if PUBLIC_URL:
            return PUBLIC_URL
        host = self.headers.get('Host') or f'127.0.0.1:{PORT}'
        proto = self.headers.get('X-Forwarded-Proto') or 'http'
        return f'{proto}://{host}'

    def latest(self) -> dict:
        body = {'version': CONFIG['version']}
        if CONFIG['url']:
            body['url'] = CONFIG['url']
        download = CONFIG['downloadUrl']
        if not download:
            apk = find_apk()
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
            file = (APK_DIR / name).resolve()
            if file.parent != APK_DIR or not file.is_file():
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


def main() -> None:
    if not CONFIG['url'] and not CONFIG['downloadUrl'] and not find_apk():
        print('警告：url、downloadUrl 都未配置，APK 目录也没有匹配当前版本的文件，客户端会拒绝这次更新结果。', flush=True)
    print(f'更新服务已启动：http://{HOST}:{PORT}', flush=True)
    print(f'最新版本：{CONFIG["version"]}  APK 目录：{APK_DIR}', flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == '__main__':
    main()
