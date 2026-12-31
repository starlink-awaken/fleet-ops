"""i9_forensics_health 健康判定测试（hermetic：mock _ssh）。"""
import importlib.util
import json
import subprocess
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location("i9fh_test", ROOT / "tools" / "i9_forensics_health.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class I9ForensicsHealthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load()

    def _run(self, i9_rc, i9_out, lxc_rc, lxc_obj):
        import time
        out = json.dumps(lxc_obj) if lxc_obj is not None else ""
        def fake_ssh(host, cmd, timeout=25):
            if "systemctl is-active i9-journal-forwarder" in cmd:
                return i9_rc, i9_out
            return lxc_rc, (out + "\n" if out else "")
        with mock.patch.object(self.mod, "_ssh", side_effect=fake_ssh), \
             mock.patch.object(self.mod.time, "time", return_value=1_800_000_000.0):
            return self.mod.check(stale_sec=600.0)

    def test_ok_when_both_services_active_and_recent_line(self):
        from datetime import datetime, timezone
        ts = datetime.fromtimestamp(1_800_000_000.0 - 30, timezone.utc).isoformat()
        res = self._run(0, "active\nenabled\nup 5 min", 0,
                        {"receiver_active": "active", "receiver_enabled": "enabled", "rows": 123,
                         "last_ts": ts})
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["verdict"], "ok")
        self.assertEqual(res["rows"], 123)

    def test_degraded_when_forwarder_inactive(self):
        from datetime import datetime, timezone
        ts = datetime.fromtimestamp(1_800_000_000.0 - 10, timezone.utc).isoformat()
        res = self._run(0, "inactive\ndisabled\nup 5 min", 0,
                        {"receiver_active": "active", "receiver_enabled": "enabled", "rows": 1,
                         "last_ts": ts})
        self.assertFalse(res["ok"])
        self.assertEqual(res["verdict"], "degraded")
        self.assertFalse(res["checks"]["forwarder_ok"])

    def test_stale_data_is_degraded(self):
        from datetime import datetime, timezone
        ts = datetime.fromtimestamp(1_800_000_000.0 - 3600, timezone.utc).isoformat()
        res = self._run(0, "active\nenabled\nup 1 h", 0,
                        {"receiver_active": "active", "receiver_enabled": "enabled", "rows": 1,
                         "last_ts": ts})
        self.assertFalse(res["ok"])
        self.assertEqual(res["verdict"], "degraded")
        self.assertFalse(res["checks"]["fresh"])

    def test_small_clock_skew_is_still_fresh(self):
        from datetime import datetime, timezone
        # LXC 时钟略快于本机：received_at 比本机 now 还晚 0.5 秒
        ts = datetime.fromtimestamp(1_800_000_000.0 + 0.5, timezone.utc).isoformat()
        res = self._run(0, "active\nenabled\nup 5 min", 0,
                        {"receiver_active": "active", "receiver_enabled": "enabled", "rows": 1,
                         "last_ts": ts})
        self.assertTrue(res["ok"], res)
        self.assertLess(res["freshness_s"], 0)

    def test_i9_unreachable_still_reports_lxc_last_ts(self):
        from datetime import datetime, timezone
        ts = datetime.fromtimestamp(1_800_000_000.0 - 120, timezone.utc).isoformat()
        res = self._run(255, "", 0,
                        {"receiver_active": "active", "receiver_enabled": "enabled", "rows": 7,
                         "last_ts": ts})
        self.assertFalse(res["ok"])
        self.assertEqual(res["verdict"], "i9-unreachable")
        self.assertEqual(res["last_received_at"], ts)
        self.assertEqual(res["rows"], 7)


class I9ForensicsRepairTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load()

    def test_repair_restarts_only_inactive_services(self):
        calls = []
        def fake_ssh(host, cmd, timeout=25):
            calls.append((host, cmd))
            return 0, ""
        res = {"i9_reachable": True, "lxc_reachable": True,
               "forwarder_active": "inactive", "receiver_active": "active"}
        with mock.patch.object(self.mod, "_ssh", side_effect=fake_ssh):
            actions = self.mod.repair(res)
        self.assertEqual(len(actions), 1)
        self.assertIn("i9-journal-forwarder", actions[0])
        self.assertEqual(len(calls), 1)
        self.assertIn("systemctl restart i9-journal-forwarder", calls[0][1])

    def test_repair_noop_when_healthy(self):
        calls = []
        def fake_ssh(*a, **k):
            calls.append(a)
            return 0, ""
        res = {"i9_reachable": True, "lxc_reachable": True,
               "forwarder_active": "active", "receiver_active": "active", "ok": True}
        with mock.patch.object(self.mod, "_ssh", side_effect=fake_ssh):
            self.assertEqual(self.mod.repair(res), [])
        self.assertEqual(calls, [])

    def test_repair_skips_unreachable_hosts(self):
        calls = []
        def fake_ssh(*a, **k):
            calls.append(a)
            return 0, ""
        res = {"i9_reachable": False, "lxc_reachable": False,
               "forwarder_active": None, "receiver_active": None}
        with mock.patch.object(self.mod, "_ssh", side_effect=fake_ssh):
            self.assertEqual(self.mod.repair(res), [])
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
