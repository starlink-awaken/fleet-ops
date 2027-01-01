"""i9_forensics_health 健康判定测试（hermetic：mock _ssh）。"""
import importlib.util
import json
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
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


class I9ForensicsFallbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load()

    def test_fallback_i9_tailnet_and_lxc_tailnet_when_lan_unreachable(self):
        from datetime import datetime, timezone
        now = 1_800_000_000.0
        ts = datetime.fromtimestamp(now - 20, timezone.utc).isoformat()
        lxc_obj = json.dumps({"receiver_active": "active", "receiver_enabled": "enabled",
                              "rows": 99, "last_ts": ts})

        def fake_ssh(host, cmd, timeout=25, **kw):
            if host == f"root@{self.mod.I9_HOST}":
                return 255, ""
            if host == f"root@{self.mod.I9_FALLBACK_HOSTS[0]}":
                return 0, "active\nenabled\nup 3 h"
            if "pct exec 100" in cmd and host == f"root@{self.mod.PVE_HOST}":
                return 255, ""
            if host == f"root@{self.mod.LXC_FALLBACK_HOST}":
                return 0, lxc_obj + "\n"
            return 255, ""

        with mock.patch.object(self.mod, "_ssh", side_effect=fake_ssh), \
             mock.patch.object(self.mod.time, "time", return_value=now):
            res = self.mod.check(stale_sec=600.0)
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["i9_reachable"])
        self.assertEqual(res["i9_target"], f"root@{self.mod.I9_FALLBACK_HOSTS[0]}")
        self.assertEqual(res["lxc_via"], "lxc-tailnet-direct")
        self.assertEqual(res["rows"], 99)


class I9ForensicsRealSshSignatureTest(unittest.TestCase):
    """不经 mock _ssh，直接打桩 subprocess.run 验证真实 _ssh 的 key/extra_opts 参数拼装与调用。"""

    def test_real_ssh_accepts_key_and_extra_opts(self):
        mod = I9ForensicsFallbackTests.mod
        captured = {}

        class R:
            returncode = 0
            stdout = "ok"
            stderr = ""

        def fake_run(argv, **kw):
            captured["argv"] = argv
            captured["kw"] = kw
            return R()

        with mock.patch.object(mod.subprocess, "run", side_effect=fake_run):
            rc, out = mod._ssh("root@1.2.3.4", "echo ok", key="/tmp/k1",
                               extra_opts=["-o", "ProxyCommand=ssh -o BatchMode=yes x nc %h %p"])
        self.assertEqual((rc, out), (0, "ok"))
        argv = captured["argv"]
        self.assertIn("ProxyCommand=ssh -o BatchMode=yes x nc %h %p", " ".join(argv))
        self.assertNotIn("ProxyCommand=none", argv, "显式传 extra_opts 时不得残留 ProxyCommand=none 覆盖")
        self.assertIn("/tmp/k1", argv)
        self.assertEqual(captured["kw"].get("timeout"), 25)
