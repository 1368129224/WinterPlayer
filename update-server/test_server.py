import http.client
import json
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


if __name__ == '__main__':
    unittest.main()
