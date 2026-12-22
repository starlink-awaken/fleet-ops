import hashlib
import importlib.util
import pathlib
import socket
import json
import urllib.error
import unittest


ROOT = pathlib.Path(__file__).resolve().parent.parent
MODULE_PATH = ROOT / "tools" / "derp_external_watchdog.py"
spec = importlib.util.spec_from_file_location("derp_external_watchdog", MODULE_PATH)
watchdog = importlib.util.module_from_spec(spec)
assert spec and spec.loader
spec.loader.exec_module(watchdog)


class DerpExternalWatchdogContractTests(unittest.TestCase):
    def test_region_906_defaults_are_pinned(self):
        self.assertEqual(watchdog.DEFAULT_HOST, "82.156.154.76")
        self.assertEqual(watchdog.DEFAULT_PORT, 8443)
        self.assertEqual(watchdog.DEFAULT_STUN_PORT, 3478)
        self.assertEqual(len(watchdog.DEFAULT_CERT_SHA256), 64)

    def test_stun_packet_has_tailscale_attributes_and_fingerprint(self):
        packet = watchdog._stun_packet()
        self.assertEqual(packet[:2], b"\x00\x01")
        self.assertEqual(struct_unpack_length(packet), len(packet) - 20)
        self.assertIn(b"tailnode", packet)
        self.assertEqual(len(packet), 40)

    def test_probe_result_requires_both_planes(self):
        original_https = watchdog.probe_https
        original_stun = watchdog.probe_stun
        try:
            watchdog.probe_https = lambda *args: (True, "HTTP 200")
            watchdog.probe_stun = lambda *args: (False, "timeout")
            result = watchdog.probe_once("127.0.0.1", 8443, 3478, "a" * 64, 1)
            self.assertFalse(result["ok"])
            self.assertTrue(result["https"]["ok"])
            self.assertFalse(result["stun"]["ok"])
        finally:
            watchdog.probe_https = original_https
            watchdog.probe_stun = original_stun

    def test_state_round_trip_is_private_and_atomic(self):
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "state" / "watchdog.json"
            watchdog._write_state(path, {"failed": False})
            self.assertEqual(watchdog._read_state(path), {"failed": False})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_failed_probe_persists_state_when_push_url_is_missing(self):
        import tempfile

        original_probe = watchdog.probe_once
        try:
            watchdog.probe_once = lambda *args: {
                "host": "127.0.0.1",
                "port": 8443,
                "stun_port": 3478,
                "https": {"ok": False, "detail": "connection refused"},
                "stun": {"ok": False, "detail": "timeout"},
                "ok": False,
                "observed_at": 1,
            }
            with tempfile.TemporaryDirectory() as directory:
                state_path = pathlib.Path(directory) / "state.json"
                rc = watchdog.main(
                    [
                        "--state",
                        str(state_path),
                        "--push-url",
                        str(pathlib.Path(directory) / "missing-push-url"),
                    ]
                )
                self.assertEqual(rc, 2)
                self.assertTrue(state_path.exists())
                state = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertTrue(state["failed"])
                self.assertEqual(state["last_result"]["https"]["detail"], "connection refused")
                self.assertIn("FileNotFoundError", state["last_push_error"])
        finally:
            watchdog.probe_once = original_probe

    def test_failed_probe_without_due_alert_still_persists_result(self):
        import tempfile

        original_probe = watchdog.probe_once
        try:
            watchdog.probe_once = lambda *args: {
                "host": "127.0.0.1",
                "port": 8443,
                "stun_port": 3478,
                "https": {"ok": False, "detail": "connection refused"},
                "stun": {"ok": False, "detail": "timeout"},
                "ok": False,
                "observed_at": 1,
            }
            with tempfile.TemporaryDirectory() as directory:
                state_path = pathlib.Path(directory) / "state.json"
                state_path.write_text(
                    json.dumps({"failed": True, "last_alert": 2_000_000_000}),
                    encoding="utf-8",
                )
                rc = watchdog.main(["--state", str(state_path)])
                self.assertEqual(rc, 1)
                state = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertTrue(state["failed"])
                self.assertEqual(state["last_result"]["stun"]["detail"], "timeout")
        finally:
            watchdog.probe_once = original_probe

    def test_recovery_persists_state_when_recovery_push_fails(self):
        import tempfile

        original_probe = watchdog.probe_once
        try:
            watchdog.probe_once = lambda *args: {
                "host": "127.0.0.1",
                "port": 8443,
                "stun_port": 3478,
                "https": {"ok": True, "detail": "HTTP 200"},
                "stun": {"ok": True, "detail": "ok"},
                "ok": True,
                "observed_at": 1,
            }
            with tempfile.TemporaryDirectory() as directory:
                state_path = pathlib.Path(directory) / "state.json"
                state_path.write_text(json.dumps({"failed": True}), encoding="utf-8")
                rc = watchdog.main(
                    [
                        "--state",
                        str(state_path),
                        "--push-url",
                        str(pathlib.Path(directory) / "missing-push-url"),
                    ]
                )
                self.assertEqual(rc, 2)
                state = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertFalse(state["failed"])
                self.assertTrue(state["last_result"]["ok"])
                self.assertIn("FileNotFoundError", state["last_push_error"])
                self.assertTrue(state["recovery_alert_pending"])
        finally:
            watchdog.probe_once = original_probe

    def test_recovery_alert_pending_clears_after_retry_succeeds(self):
        import tempfile

        original_probe = watchdog.probe_once
        original_push = watchdog._push
        push_calls = []
        try:
            watchdog.probe_once = lambda *args: {
                "host": "127.0.0.1",
                "port": 8443,
                "stun_port": 3478,
                "https": {"ok": True, "detail": "HTTP 200"},
                "stun": {"ok": True, "detail": "ok"},
                "ok": True,
                "observed_at": 1,
            }

            def fail_once(path, message):
                push_calls.append(message)
                if len(push_calls) == 1:
                    raise RuntimeError("push HTTP 503")

            watchdog._push = fail_once
            with tempfile.TemporaryDirectory() as directory:
                state_path = pathlib.Path(directory) / "state.json"
                state_path.write_text(json.dumps({"failed": True}), encoding="utf-8")
                first_rc = watchdog.main(["--state", str(state_path)])
                first_state = json.loads(state_path.read_text(encoding="utf-8"))
                second_rc = watchdog.main(["--state", str(state_path)])
                second_state = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertEqual(first_rc, 2)
                self.assertTrue(first_state["recovery_alert_pending"])
                self.assertEqual(second_rc, 0)
                self.assertFalse(second_state["recovery_alert_pending"])
                self.assertIsNone(second_state["last_push_error"])
                self.assertEqual(len(push_calls), 2)
        finally:
            watchdog.probe_once = original_probe
            watchdog._push = original_push

    def test_push_error_summary_does_not_leak_url_or_query(self):
        original_push = watchdog._push
        try:
            def fail_push(path, message):
                raise urllib.error.URLError("https://push.example/send?token=SECRET")

            watchdog._push = fail_push
            state = {}
            self.assertFalse(
                watchdog._try_push(
                    state,
                    pathlib.Path("/tmp/push-url-with-secret"),
                    "message",
                    "失败",
                    1,
                )
            )
            self.assertEqual(state["last_push_error"], "URLError")
            self.assertNotIn("SECRET", json.dumps(state, ensure_ascii=False))
            self.assertNotIn("push.example", json.dumps(state, ensure_ascii=False))
        finally:
            watchdog._push = original_push


def struct_unpack_length(packet):
    return int.from_bytes(packet[2:4], "big")


if __name__ == "__main__":
    unittest.main()
