"""HawkUI ops-center 访问开启 Basic Auth 的 Prometheus 时不应 401/0 数据，且凭据不外泄。"""
import asyncio
import base64
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from hawkui import server


class _MockPromHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        expected = "Basic " + base64.b64encode(b"admin:unit-test-prom-pw").decode()
        self.server.seen_headers.append(self.headers.get("Authorization"))
        if self.path == "/open":
            body = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.headers.get("Authorization") != expected:
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="prometheus"')
            self.end_headers()
            return
        if self.path == "/-/healthy":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"Prometheus Server is Healthy.\n")
            return
        body = json.dumps({"status": "success", "data": {"groups": [
            {"rules": [{"name": "TestFiring", "state": "firing",
                        "alerts": [{"labels": {"instance": "test-node"}, "activeAt": "2026-12-31T00:00:00Z"}]}]}
        ]}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_a):
        pass


class OpsCenterPromAuthTests(unittest.TestCase):
    def setUp(self):
        self.s1 = ThreadingHTTPServer(("127.0.0.1", 0), _MockPromHandler)
        self.s1.seen_headers = []
        self.s2 = ThreadingHTTPServer(("127.0.0.1", 0), _MockPromHandler)
        self.s2.seen_headers = []
        for srv in (self.s1, self.s2):
            threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.p = f"http://127.0.0.1:{self.s1.server_address[1]}"
        self.other = f"http://127.0.0.1:{self.s2.server_address[1]}"
        self.td = tempfile.TemporaryDirectory()
        cred_dir = Path(self.td.name) / ".config" / "genesis"
        cred_dir.mkdir(parents=True)
        (cred_dir / "prometheus-admin-password.txt").write_text("unit-test-prom-pw\n")
        env_clean = {k: v for k, v in os.environ.items() if k not in ("FLEET_PROM_USER", "FLEET_PROM_PASS")}
        self._patches = [
            mock.patch.object(server, "PROM", self.p),
            mock.patch.object(server.Path, "home", return_value=Path(self.td.name)),
            mock.patch.dict(os.environ, env_clean, clear=True),
        ]
        for pt in self._patches:
            pt.start()

    def tearDown(self):
        for pt in reversed(self._patches):
            pt.stop()
        self.s1.shutdown(); self.s1.server_close()
        self.s2.shutdown(); self.s2.server_close()
        self.td.cleanup()

    def test_http_json_authenticates_against_prometheus(self):
        d = server._http_json(f"{self.p}/api/v1/rules")
        self.assertIsNotNone(d, "_http_json 未带认证导致拿到 None")
        self.assertEqual(d["data"]["groups"][0]["rules"][0]["name"], "TestFiring")

    def test_ops_firing_returns_real_firing_alerts(self):
        resp = asyncio.run(server.h_ops_firing(None))
        data = json.loads(resp.body.decode())
        self.assertEqual(len(data["firing"]), 1)
        self.assertEqual(data["firing"][0]["labels"]["instance"], "test-node")

    def test_health_check_prom_endpoint_returns_200(self):
        self.assertEqual(server._dep_http_status(f"{self.p}/-/healthy"), 200)

    def test_authorization_never_sent_to_non_prometheus_host(self):
        d = server._http_json(f"{self.other}/open")
        self.assertEqual(d, {"ok": True})
        self.assertTrue(all(h is None for h in self.s2.seen_headers),
                        f"Authorization 泄露到非 Prometheus 端点: {self.s2.seen_headers}")


if __name__ == "__main__":
    unittest.main()
