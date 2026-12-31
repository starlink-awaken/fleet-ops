"""sink.py（AM 审计落盘 + 转发中央网关）回归测试。"""
import importlib.util
import io
import json
import os
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock
import unittest

ROOT = Path(__file__).resolve().parent.parent


def _load_sink(out_dir, gateway_url="http://127.0.0.1:19210/alert"):
    spec = importlib.util.spec_from_file_location("sink_mod_test", ROOT / "deploy" / "monitoring-scripts" / "sink.py")
    mod = importlib.util.module_from_spec(spec)
    with mock.patch.dict(os.environ, {"GENESIS_SINK_OUT_DIR": str(out_dir), "OBS_ALERT_FORWARD_URL": gateway_url}):
        spec.loader.exec_module(mod)
    return mod


class SinkForwardTests(unittest.TestCase):
    def test_forward_bypasses_proxy_and_handles_error(self):
        with tempfile.TemporaryDirectory() as td:
            mod = _load_sink(Path(td))
            resp = mock.MagicMock()
            resp.__enter__.return_value.status = 200
            resp.__enter__.return_value.__exit__.return_value = False
            with mock.patch.object(mod._OPENER, "open", return_value=resp) as m_open:
                self.assertEqual(mod.forward({"x": 1}), 200)
                self.assertEqual(m_open.call_count, 1)
            with mock.patch.object(mod._OPENER, "open", side_effect=urllib.error.URLError("timeout")), \
                 mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                self.assertIsNone(mod.forward({"x": 1}))
                self.assertIn("forward failed", err.getvalue())

    def test_jsonl_records_fwd_status_and_health_not_blocked_by_slow_forward(self):
        with tempfile.TemporaryDirectory() as td:
            mod = _load_sink(Path(td))
            srv = mod.create_server("127.0.0.1", 0)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            port = srv.server_address[1]
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            orig_forward = mod.forward

            def slow_fail(payload):
                time.sleep(1.2)
                return None

            mod.forward = slow_fail
            try:
                def post():
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/alerts",
                        data=json.dumps({"alerts": [{"labels": {"alertname": "TestA"}}]}).encode(),
                        headers={"Content-Type": "application/json"}, method="POST")
                    return opener.open(req, timeout=5).read().decode()

                result = []
                pt = threading.Thread(target=lambda: result.append(post()))
                pt.start()
                time.sleep(0.25)
                t0 = time.monotonic()
                with opener.open(f"http://127.0.0.1:{port}/health", timeout=2) as r:
                    self.assertEqual(r.read(), b"ok")
                health_elapsed = time.monotonic() - t0
                pt.join(timeout=5)
                self.assertLess(health_elapsed, 0.5, f"/health blocked by slow forward: {health_elapsed}s")
                self.assertEqual(result[0], "ok fwd=None")

                files = list(Path(td).glob("*.jsonl"))
                self.assertEqual(len(files), 1)
                rec = json.loads(files[0].read_text().strip())
                self.assertIsNone(rec["fwd_status"])
                self.assertEqual(rec["payload"]["alerts"][0]["labels"]["alertname"], "TestA")
            finally:
                mod.forward = orig_forward
                srv.shutdown()
                srv.server_close()

    def test_log_message_only_non2xx_on_stderr(self):
        # 2026-12-31 修订：2xx 请求已全部带 received_at_utc/fwd_status 落盘到按日 JSONL，
        # 再写 stderr 会把 sink-error.log 无限撑大（实测 6.5MB 几乎全是 200 行）。
        # 契约：health 与 POST 200 静默；非 2xx 仍写 stderr；POST 落盘见上一条测试。
        with tempfile.TemporaryDirectory() as td:
            mod = _load_sink(Path(td))
            h = mod.Handler.__new__(mod.Handler)
            h.client_address = ("127.0.0.1", 12345)
            with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                h.log_message('"%s" %s %s', "GET /health HTTP/1.1", "200", "-")
                h.log_message('"%s" %s %s', "POST /alerts HTTP/1.1", "200", "-")
                self.assertEqual(err.getvalue(), "", "2xx 访问日志不应重复写 stderr")
                h.log_message('"%s" %s %s', "POST /alerts HTTP/1.1", "500", "-")
                self.assertIn("POST /alerts", err.getvalue(), "非 2xx 访问日志必须写 stderr")


if __name__ == "__main__":
    unittest.main()
