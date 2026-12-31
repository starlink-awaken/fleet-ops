"""版本化 bark_bridge 快照的瞬时网络错误重试契约测试（零真实网络/零真实文件日志）。"""
import importlib.util
import socket
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
MOD_PATH = ROOT / "deploy" / "monitoring-scripts" / "bark_bridge.py"


def load_module(tmpdir: str):
    spec = importlib.util.spec_from_file_location("bark_bridge_snapshot", str(MOD_PATH))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    key_file = Path(tmpdir) / "bark-key"
    key_file.write_text("dummy-key\n", encoding="utf-8")
    mod.KEY_PATH = str(key_file)
    return mod


class _FakeResp:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n):
        return b'{"code":200}'


class BarkBridgeRetryTests(unittest.TestCase):
    def test_transient_timeout_then_success_logs_retry(self):
        with tempfile.TemporaryDirectory() as td:
            mod = load_module(td)
            logs = []
            opener = mock.Mock()
            opener.open.side_effect = [TimeoutError("timed out"), _FakeResp()]
            with mock.patch.object(mod.urllib.request, "build_opener", return_value=opener), \
                 mock.patch.object(mod.time, "sleep", return_value=None), \
                 mock.patch.object(mod, "log", side_effect=lambda r: logs.append(r)):
                code, body = mod.bark_send("t", "b")
            self.assertEqual(code, 200)
            self.assertEqual(opener.open.call_count, 2)
            self.assertTrue(any(r.get("event") == "retry" for r in logs))
            self.assertNotIn("dummy-key", str(logs))

    def test_http_403_not_retried(self):
        with tempfile.TemporaryDirectory() as td:
            mod = load_module(td)
            opener = mock.Mock()
            opener.open.side_effect = urllib.error.HTTPError("https://api.day.app/x", 403, "Forbidden", {}, None)
            with mock.patch.object(mod.urllib.request, "build_opener", return_value=opener), \
                 mock.patch.object(mod, "log"):
                with self.assertRaises(urllib.error.HTTPError):
                    mod.bark_send("t", "b")
            self.assertEqual(opener.open.call_count, 1)

    def test_persistent_timeout_bounded_to_max_attempts(self):
        with tempfile.TemporaryDirectory() as td:
            mod = load_module(td)
            opener = mock.Mock()
            opener.open.side_effect = socket.timeout("always timeout")
            with mock.patch.object(mod.urllib.request, "build_opener", return_value=opener), \
                 mock.patch.object(mod.time, "sleep", return_value=None), \
                 mock.patch.object(mod, "log"):
                with self.assertRaises(TimeoutError):
                    mod.bark_send("t", "b")
            self.assertEqual(opener.open.call_count, mod.BARK_MAX_ATTEMPTS)

    def test_ssl_or_dns_urlerror_is_treated_transient(self):
        with tempfile.TemporaryDirectory() as td:
            mod = load_module(td)
            opener = mock.Mock()
            opener.open.side_effect = [urllib.error.URLError(socket.timeout("ssl handshake timeout")), _FakeResp()]
            with mock.patch.object(mod.urllib.request, "build_opener", return_value=opener), \
                 mock.patch.object(mod.time, "sleep", return_value=None), \
                 mock.patch.object(mod, "log"):
                code, _ = mod.bark_send("t", "b")
            self.assertEqual(code, 200)
            self.assertEqual(opener.open.call_count, 2)


if __name__ == "__main__":
    unittest.main()
