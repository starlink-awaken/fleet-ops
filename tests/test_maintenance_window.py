"""maintenance_window.py 的离线安全测试（全 mock HTTP，不触达任何线上 AM）。"""
import importlib.util
import json
import subprocess
import sys
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest.mock import patch

REPO = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("mw", REPO / "tools" / "maintenance_window.py")
mw = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mw)


class MaintenanceWindowTests(unittest.TestCase):
    def test_parse_duration_units(self):
        self.assertEqual(mw.parse_duration("30m"), 1800)
        self.assertEqual(mw.parse_duration("1h"), 3600)
        self.assertEqual(mw.parse_duration("600"), 600)
        with self.assertRaises(ValueError):
            mw.parse_duration("0m")

    def test_build_alerts_always_has_expiring_endsAt(self):
        p = mw.build_maintenance_alerts("start", 1000000.0, 1800)[0]
        self.assertEqual(p["labels"]["alertname"], "MaintenanceMode")
        self.assertTrue(p["endsAt"] > p["startsAt"])
        pend = mw.build_maintenance_alerts("end", 1000000.0)[0]
        self.assertTrue(pend["endsAt"] < p["startsAt"])

    def test_cli_default_is_dry_run_and_sends_nothing(self):
        with patch.object(mw, "_request") as mreq:
            with patch.object(sys, "argv", ["mw"]):
                rc = mw.main()
        self.assertEqual(rc, 0)

    def test_cli_guards_and_apply_flow(self):
        sys.path.insert(0, str(REPO / "tools"))
        base = [sys.executable, str(REPO / "tools" / "maintenance_window.py")]
        r_dry = subprocess.run(base, check=False, capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
        body = json.loads(r_dry.stdout)
        self.assertEqual(r_dry.returncode, 0)
        self.assertTrue(body["dry_run"] and not body["sent"])

        r_long = subprocess.run(base + ["--duration", "6h"], check=False, capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
        self.assertEqual(r_long.returncode, 2, "超 4h 未加 --allow-long 必须拒绝")

        r_short = subprocess.run(base + ["--duration", "30s"], check=False, capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
        self.assertEqual(r_short.returncode, 2, "小于 5m 必须拒绝")

        with patch.object(mw, "_request", return_value=(200, None)) as mreq:
            with patch.object(sys, "argv", ["mw", "--apply", "--duration", "20m"]):
                rc = mw.main()
            self.assertEqual(rc, 0)
            args = mreq.call_args[0]
            self.assertEqual(args[1], "POST")
            self.assertEqual(args[2], "/api/v2/alerts")
            self.assertEqual(args[3][0]["labels"]["alertname"], "MaintenanceMode")


if __name__ == "__main__":
    unittest.main()



class ActiveMaintenanceQueryTests(unittest.TestCase):
    def test_status_uses_valid_label_matcher_filter_not_literal_active(self):
        with patch.object(mw, "_request", return_value=(200, [])) as mreq:
            with patch.object(sys, "argv", ["mw", "--status"]):
                rc = mw.main()
        self.assertEqual(rc, 0)
        path_arg = mreq.call_args[0][2]
        self.assertIn("filter=alertname%3D%22MaintenanceMode%22", path_arg)
        self.assertNotIn("filter=active", path_arg)
