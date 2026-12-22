import importlib.util
import json
import pathlib
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parent.parent
MODULE_PATH = ROOT / "tools" / "derp_multi_external_watchdog.py"
spec = importlib.util.spec_from_file_location("derp_multi_external_watchdog", MODULE_PATH)
watchdog = importlib.util.module_from_spec(spec)
assert spec and spec.loader
spec.loader.exec_module(watchdog)


class DerpMultiExternalWatchdogTests(unittest.TestCase):
    def _config(self, directory):
        path = pathlib.Path(directory) / "derp.toml"
        path.write_text(
            """
[[region]]
region_id = 900
code = "shanghai"
label = "derp-sh"
hostname = "derp.example"
ipv4 = ""
cert_name = "derp.example"
host_id = "host-a"
port = 8443

[[region]]
region_id = 906
code = "light"
label = "derp-light"
hostname = "203.0.113.9"
ipv4 = "203.0.113.9"
cert_name = "sha256-raw:" + "a" * 64
host_id = "host-b"
port = 8443
""".replace('"sha256-raw:" + "a" * 64', '"sha256-raw:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"'),
            encoding="utf-8",
        )
        return path

    def test_load_regions_preserves_pin_and_cn_forms(self):
        with tempfile.TemporaryDirectory() as directory:
            rows = watchdog.load_regions(self._config(directory))
        self.assertEqual([row["region_id"] for row in rows], [900, 906])
        self.assertIsNone(rows[0]["cert_sha256"])
        self.assertTrue(str(rows[1]["cert_sha256"]).startswith("sha256-raw:"))

    def test_probe_all_requires_both_planes_per_region(self):
        original = watchdog.probe_region
        try:
            def fake(region, timeout):
                ok = int(region["region_id"]) == 900
                return {
                    "region_id": region["region_id"],
                    "label": region["label"],
                    "host_id": region["host_id"],
                    "hostname": region["hostname"],
                    "port": region["port"],
                    "stun_port": region["stun_port"],
                    "https": {"ok": ok, "detail": "HTTP 200" if ok else "timeout"},
                    "stun": {"ok": ok, "detail": "ok" if ok else "timeout"},
                    "ok": ok,
                    "latency_ms": 1.0,
                    "observed_at": 1,
                }
            watchdog.probe_region = fake
            with tempfile.TemporaryDirectory() as directory:
                result = watchdog.probe_all(watchdog.load_regions(self._config(directory)), 1)
        finally:
            watchdog.probe_region = original
        self.assertFalse(result["ok"])
        self.assertEqual(result["failed_regions"], [906])
        self.assertEqual(result["region_count"], 2)

    def test_failed_probe_and_push_failure_still_persist_state(self):
        original_probe = watchdog.probe_all
        try:
            watchdog.probe_all = lambda *args: {
                "schema_version": 1,
                "observed_at": 1,
                "region_count": 2,
                "failed_regions": [906],
                "ok": False,
                "regions": {"906": {"ok": False}},
            }
            with tempfile.TemporaryDirectory() as directory:
                state_path = pathlib.Path(directory) / "state.json"
                rc = watchdog.main(
                    ["--state", str(state_path), "--push-url", str(pathlib.Path(directory) / "missing")]
                )
                state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(rc, 2)
            self.assertTrue(state["failed"])
            self.assertEqual(state["last_result"]["failed_regions"], [906])
            self.assertIn("FileNotFoundError", state["last_push_error"])
        finally:
            watchdog.probe_all = original_probe

    def test_dry_run_does_not_write_state(self):
        original_probe = watchdog.probe_all
        try:
            watchdog.probe_all = lambda *args: {
                "schema_version": 1,
                "observed_at": 1,
                "region_count": 0,
                "failed_regions": [],
                "ok": True,
                "regions": {},
            }
            with tempfile.TemporaryDirectory() as directory:
                state_path = pathlib.Path(directory) / "state.json"
                self.assertEqual(watchdog.main(["--state", str(state_path), "--dry-run"]), 0)
                self.assertFalse(state_path.exists())
        finally:
            watchdog.probe_all = original_probe

    def test_recovery_alert_pending_retries_and_clears(self):
        original_probe = watchdog.probe_all
        original_push = watchdog._push
        calls = []
        try:
            healthy = {
                "schema_version": 1,
                "observed_at": 1,
                "region_count": 2,
                "failed_regions": [],
                "ok": True,
                "regions": {},
            }
            watchdog.probe_all = lambda *args: healthy

            def fail_once(path, message):
                calls.append(message)
                if len(calls) == 1:
                    raise RuntimeError("push HTTP 503")

            watchdog._push = fail_once
            with tempfile.TemporaryDirectory() as directory:
                state_path = pathlib.Path(directory) / "state.json"
                state_path.write_text(
                    json.dumps({"failed": False, "recovery_alert_pending": True}),
                    encoding="utf-8",
                )
                first_rc = watchdog.main(["--state", str(state_path)])
                first_state = json.loads(state_path.read_text(encoding="utf-8"))
                second_rc = watchdog.main(["--state", str(state_path)])
                second_state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(first_rc, 2)
            self.assertTrue(first_state["recovery_alert_pending"])
            self.assertEqual(second_rc, 0)
            self.assertFalse(second_state["recovery_alert_pending"])
            self.assertIsNone(second_state["last_push_error"])
            self.assertEqual(len(calls), 2)
        finally:
            watchdog.probe_all = original_probe
            watchdog._push = original_push


if __name__ == "__main__":
    unittest.main()
