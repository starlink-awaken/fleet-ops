"""service_ctl 的安全约束测试。

核心是"宁可拒绝，不可误停"：
- 未声明 manage 的服务必须拒绝
- 跨机服务必须拒绝
- 默认 dry-run，不加 --yes 不执行
- 本机识别必须能处理 hostname/id/address 不一致（MBP 的 hostname 是 mbp）
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest import mock

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import service_ctl as sc  # noqa: E402


class ParseManageTest(unittest.TestCase):
    def test_valid_launchd(self):
        self.assertEqual(sc.parse_manage({"manage": "launchd:com.x.y"}),
                         ("launchd", "com.x.y"))

    def test_valid_watchdog(self):
        self.assertEqual(sc.parse_manage({"manage": "watchdog:hawkui"}),
                         ("watchdog", "hawkui"))

    def test_missing_manage_is_none(self):
        self.assertIsNone(sc.parse_manage({}))

    def test_unknown_kind_is_none(self):
        self.assertIsNone(sc.parse_manage({"manage": "systemd:foo"}))

    def test_malformed_is_none(self):
        self.assertIsNone(sc.parse_manage({"manage": "launchd"}))
        self.assertIsNone(sc.parse_manage({"manage": ""}))


class IsLocalTest(unittest.TestCase):
    def test_matches_by_tailnet_ip(self):
        with mock.patch.object(sc, "LOCAL_IP", "100.68.80.44"), \
             mock.patch.object(sc, "LOCAL_NAMES", {"mbp"}):
            self.assertTrue(sc.is_local({"host": "infer-01", "address": "100.68.80.44"}))

    def test_ip_mismatch_falls_back_to_name(self):
        with mock.patch.object(sc, "LOCAL_IP", "100.68.80.44"), \
             mock.patch.object(sc, "LOCAL_NAMES", {"mbp"}):
            self.assertFalse(sc.is_local({"host": "unit-mac-03", "address": "100.93.88.38"}))

    def test_name_match_works_without_ip(self):
        with mock.patch.object(sc, "LOCAL_IP", None), \
             mock.patch.object(sc, "LOCAL_NAMES", {"unit-mac-03"}):
            self.assertTrue(sc.is_local({"host": "unit-mac-03"}))


class PlanTest(unittest.TestCase):
    def test_restart_is_kickstart_k(self):
        cmds = sc.plan("launchd", "com.x.y", "restart")
        self.assertEqual(len(cmds), 1)
        self.assertIn("kickstart", cmds[0])
        self.assertIn("-k", cmds[0])

    def test_start_is_kickstart(self):
        cmds = sc.plan("launchd", "com.x.y", "start")
        self.assertIn("kickstart", cmds[0])
        self.assertNotIn("-k", cmds[0])

    def test_stop_uses_bootout(self):
        cmds = sc.plan("launchd", "com.x.y", "stop")
        self.assertTrue(any("bootout" in c for c in cmds))

    def test_watchdog_has_no_commands(self):
        """watchdog 托管的服务本工具不提供启停（需先停 watchdog）。"""
        self.assertEqual(sc.plan("watchdog", "hawkui", "restart"), [])


if __name__ == "__main__":
    unittest.main()
