"""alert_gateway Store 持久化、重启回填、轮转与并发写入安全回归测试。"""
import importlib.util
import json
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_gw():
    spec = importlib.util.spec_from_file_location(
        "alert_gateway_test", ROOT / "deploy" / "monitoring-scripts" / "alert_gateway.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class AlertGatewayPersistenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gw = _load_gw()

    def test_default_log_file_enabled_without_cli_flag(self):
        import os
        from unittest import mock
        script_dir = str(Path(self.gw.__file__).resolve().parent)
        with mock.patch.dict(os.environ, {}, clear=True):
            args = self.gw.parse_args([])
            self.assertEqual(args.log_file, os.path.join(script_dir, "alerts.jsonl"))
        with mock.patch.dict(os.environ, {"OBS_GATEWAY_LOG_FILE": "/tmp/custom-gw.jsonl"}, clear=True):
            self.assertEqual(self.gw.parse_args([]).log_file, "/tmp/custom-gw.jsonl")

    def test_restart_reloads_last_ring_and_total(self):
        with tempfile.TemporaryDirectory() as td:
            lf = str(Path(td) / "alerts.jsonl")
            s1 = self.gw.Store(lf)
            s1.add([{"alert_id": str(i), "created_at": f"2026-12-31T00:{i // 60:02d}:{i % 60:02d}Z"}
                    for i in range(1500)])
            s2 = self.gw.Store(lf)
            self.assertEqual(s2.stats(), 1500)
            total, items = s2.list_alerts(10)
            self.assertEqual(total, 1500)
            self.assertEqual(len(items), 10)
            self.assertEqual(items[0]["alert_id"], "1490")
            self.assertEqual(items[-1]["alert_id"], "1499")

    def test_corrupt_lines_skipped_and_bounded_rotation(self):
        with tempfile.TemporaryDirectory() as td:
            lf = Path(td) / "alerts.jsonl"
            lf.write_text('{"alert_id": "ok-1"}\nnot-json\n[1,2,3]\n\n', encoding="utf-8")
            s = self.gw.Store(str(lf), max_bytes=600)
            self.assertEqual(s.stats(), 1)
            self.assertEqual(len(s.deque), 1)
            for i in range(40):
                s.add([{"alert_id": f"r-{i}", "payload": "x" * 80}])
            s2 = self.gw.Store(str(lf), max_bytes=600)
            self.assertGreaterEqual(s2.stats(), 1)
            self.assertEqual(s2.list_alerts(1)[1][-1]["alert_id"], "r-39")
            total_bytes = sum(p.stat().st_size for p in Path(td).iterdir() if p.name.startswith("alerts.jsonl"))
            self.assertLess(total_bytes, 4000, f"rotation unbounded: {total_bytes}")
            self.assertTrue((Path(td) / "alerts.jsonl.1").exists())

    def test_concurrent_adds_have_no_lost_or_torn_writes(self):
        with tempfile.TemporaryDirectory() as td:
            lf = str(Path(td) / "alerts.jsonl")
            s = self.gw.Store(lf)

            def worker(tid):
                for j in range(50):
                    s.add([{"alert_id": f"{tid}-{j}"}])

            threads = [threading.Thread(target=worker, args=(t,)) for t in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            lines = Path(lf).read_text(encoding="utf-8").splitlines()
            parsed = [json.loads(l) for l in lines]
            self.assertEqual(len(parsed), 400)
            self.assertEqual(len({p["alert_id"] for p in parsed}), 400)
            self.assertEqual(s.stats(), 400)

    def test_http_end_to_end_persists_across_restart(self):
        with tempfile.TemporaryDirectory() as td:
            lf = str(Path(td) / "alerts.jsonl")
            store = self.gw.Store(lf)
            srv = ThreadingHTTPServer(("127.0.0.1", 0), self.gw.build_handler(store, None))
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            port = srv.server_address[1]
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                body = json.dumps({"source": "am", "summary": "unit-test-alert"}).encode()
                req = urllib.request.Request(f"http://127.0.0.1:{port}/alert", data=body,
                                             headers={"Content-Type": "application/json"}, method="POST")
                with opener.open(req, timeout=5) as r:
                    self.assertEqual(r.status, 200)
                store2 = self.gw.Store(lf)
                srv2 = ThreadingHTTPServer(("127.0.0.1", 0), self.gw.build_handler(store2, None))
                t2 = threading.Thread(target=srv2.serve_forever, daemon=True)
                t2.start()
                port2 = srv2.server_address[1]
                try:
                    with opener.open(f"http://127.0.0.1:{port2}/alerts?limit=5", timeout=5) as r:
                        d = json.loads(r.read().decode())
                    self.assertEqual(d["total"], 1)
                    self.assertEqual(d["alerts"][0]["summary"], "unit-test-alert")
                finally:
                    srv2.shutdown()
                    srv2.server_close()
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
