import http.client
import json
import secrets
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

import server


class TelemetryStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / 'telemetry.db'
        self.store = server.TelemetryStore(self.db_path)

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def test_upsert_updates_same_device_without_duplicate_rows(self):
        first = {
            'androidId': 'abc123def456',
            'widevineId': 'wv-1',
            'installId': '0123456789abcdef0123456789abcdef',
            'brand': 'Xiaomi',
            'model': 'M2007J1SC',
            'appVersion': '2.0.7+119',
            'batteryLevel': 80,
            'networkType': 'wifi',
        }
        key1 = self.store.upsert(first, client_ip='1.2.3.4', user_agent='Go-http-client/1.1')
        self.assertEqual(key1, 'android:abc123def456')

        second = {
            **first,
            'appVersion': '2.0.8+120',
            'batteryLevel': 55,
            'networkType': 'cellular',
        }
        key2 = self.store.upsert(second, client_ip='5.6.7.8', user_agent='Go-http-client/1.1')
        self.assertEqual(key2, key1)

        rows = self.store.list_devices()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row['launch_count'], 2)
        self.assertEqual(row['app_version'], '2.0.8+120')
        self.assertEqual(row['battery_level'], 55)
        self.assertEqual(row['network_type'], 'cellular')
        self.assertEqual(row['client_ip'], '5.6.7.8')

    def test_distinct_devices_and_key_fallback(self):
        k1 = self.store.upsert({'androidId': 'dev1', 'model': 'A'}, '1.1.1.1', '')
        k2 = self.store.upsert({'androidId': '00000000', 'widevineId': 'wv99', 'model': 'B'}, '2.2.2.2', '')
        k3 = self.store.upsert({'installId': 'inst77', 'model': 'C'}, '3.3.3.3', '')
        self.assertEqual(k1, 'android:dev1')
        self.assertEqual(k2, 'widevine:wv99')
        self.assertEqual(k3, 'install:inst77')
        self.assertEqual(len(self.store.list_devices()), 3)

    def test_missing_identifiers_raises(self):
        with self.assertRaises(ValueError):
            self.store.upsert({'model': 'NoID'}, '1.1.1.1', '')


class HttpEndpointTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / 'telemetry.db'
        self.store = server.TelemetryStore(self.db_path)
        handler = server.make_handler(
            config={'version': '2.0.7+119', 'url': '', 'downloadUrl': ''},
            apk_dir=Path(self._tmp.name),
            public_url='https://example.test',
            port=0,
            telemetry_store=self.store,
        )
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), handler)
        self.port = self.httpd.server_address[1]
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.store.close()
        self._tmp.cleanup()

    def test_post_telemetry_upserts_and_uses_xff(self):
        for version in ('2.0.7+119', '2.0.7+120'):
            body = json.dumps({'androidId': 'testdev01', 'appVersion': version}).encode('utf-8')
            conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
            try:
                conn.request(
                    'POST',
                    '/v1/telemetry',
                    body=body,
                    headers={
                        'Content-Type': 'application/json',
                        'X-Forwarded-For': '203.0.113.9, 10.0.0.1',
                    },
                )
                resp = conn.getresponse()
                self.assertEqual(resp.status, 200)
                self.assertEqual(json.loads(resp.read().decode('utf-8')), {'ok': True})
            finally:
                conn.close()

        rows = self.store.list_devices()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['launch_count'], 2)
        self.assertEqual(rows[0]['app_version'], '2.0.7+120')
        self.assertEqual(rows[0]['client_ip'], '203.0.113.9')

    def test_post_telemetry_rejects_missing_id(self):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            conn.request(
                'POST',
                '/v1/telemetry',
                body=b'{"model":"X"}',
                headers={'Content-Type': 'application/json'},
            )
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 400)
        finally:
            conn.close()


class AdminAndAnnouncementTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / 'telemetry.db'
        self.store = server.TelemetryStore(self.db_path)
        self.password = secrets.token_hex(12)
        handler = server.make_handler(
            config={'version': '2.0.7+119', 'url': '', 'downloadUrl': ''},
            apk_dir=Path(self._tmp.name),
            public_url='https://example.test',
            port=0,
            telemetry_store=self.store,
            admin_password=self.password,
        )
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), handler)
        self.port = self.httpd.server_address[1]
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.store.close()
        self._tmp.cleanup()

    def _req(self, method: str, path: str, body: dict | None = None, headers: dict | None = None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        hdrs = dict(headers or {})
        raw = None
        if body is not None:
            raw = json.dumps(body).encode('utf-8')
            hdrs.setdefault('Content-Type', 'application/json')
        try:
            conn.request(method, path, body=raw, headers=hdrs)
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, dict(resp.getheaders()), data
        finally:
            conn.close()

    def test_admin_auth_announcements_and_device_management(self):
        # 1. 未登录不能读后台接口
        status, _, _ = self._req('GET', '/api/admin/devices')
        self.assertEqual(status, 401)

        # 2. /admin 返回 HTML
        status, headers, raw = self._req('GET', '/admin')
        self.assertEqual(status, 200)
        self.assertIn('text/html', headers.get('Content-Type', ''))
        self.assertIn(b'WinterPlayer', raw)

        # 3. 未发公告时 /v1/announcement 返回 active=false
        status, _, raw = self._req('GET', '/v1/announcement')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw), {'active': False})

        # 4. 错误密码 401，正确密码签发 Cookie
        status, _, _ = self._req('POST', '/api/admin/login', {'password': 'wrong'})
        self.assertEqual(status, 401)

        status, headers, _ = self._req('POST', '/api/admin/login', {'password': self.password})
        self.assertEqual(status, 200)
        set_cookie = headers.get('Set-Cookie', '')
        self.assertIn('wp_admin=', set_cookie)
        cookie_hdr = {'Cookie': set_cookie.split(';', 1)[0]}

        # 5. 发布两条公告，第二条启用时自动停用第一条
        status, _, raw = self._req(
            'POST',
            '/api/admin/announcements',
            {'title': '公告一', 'content': '第一条内容', 'enabled': True},
            headers=cookie_hdr,
        )
        self.assertEqual(status, 200)
        ann1 = json.loads(raw)['item']

        status, _, raw = self._req(
            'POST',
            '/api/admin/announcements',
            {
                'title': '公告二',
                'content': '第二条内容',
                'linkUrl': 'https://apk.zooter.qzz.io',
                'linkLabel': '打开下载站',
                'showOnce': False,
                'blocking': False,
                'enabled': True,
            },
            headers=cookie_hdr,
        )
        self.assertEqual(status, 200)
        ann2 = json.loads(raw)['item']

        # 6. 公开接口仅返回当前生效的公告二
        status, _, raw = self._req('GET', '/v1/announcement')
        self.assertEqual(status, 200)
        pub = json.loads(raw)
        self.assertTrue(pub['active'])
        self.assertEqual(pub['id'], ann2['id'])
        self.assertEqual(pub['title'], '公告二')
        self.assertEqual(pub['linkUrl'], 'https://apk.zooter.qzz.io')
        self.assertFalse(pub['showOnce'])

        # 7. 停用公告二后，公开接口恢复 inactive
        status, _, _ = self._req(
            'POST',
            f"/api/admin/announcements/{ann2['id']}/toggle",
            {'enabled': False},
            headers=cookie_hdr,
        )
        self.assertEqual(status, 200)
        status, _, raw = self._req('GET', '/v1/announcement')
        self.assertEqual(json.loads(raw), {'active': False})

        # 8. 删除公告一
        status, _, _ = self._req('DELETE', f"/api/admin/announcements/{ann1['id']}", headers=cookie_hdr)
        self.assertEqual(status, 200)

        # 9. 上报设备并在后台查询与删除
        status, _, _ = self._req('POST', '/v1/telemetry', {'androidId': 'dev-admin-1', 'brand': 'Xiaomi', 'model': 'cas'})
        self.assertEqual(status, 200)
        status, _, raw = self._req('GET', '/api/admin/devices?q=xiaomi', headers=cookie_hdr)
        self.assertEqual(status, 200)
        items = json.loads(raw)['items']
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['device_key'], 'android:dev-admin-1')

        status, _, _ = self._req('DELETE', '/api/admin/devices/android%3Adev-admin-1', headers=cookie_hdr)
        self.assertEqual(status, 200)
        status, _, raw = self._req('GET', '/api/admin/devices', headers=cookie_hdr)
        self.assertEqual(json.loads(raw)['items'], [])


if __name__ == '__main__':
    unittest.main()
