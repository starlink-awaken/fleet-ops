"""云 VPS 观察通道的 tailnet 回落(2026-12-10)。

背景: 单位站点没 WAN ⇒ 直连**公网 IP** 的固定观察通道**必然**连接超时 ⇒ ⇒ 8 台云 VPS 被
采集器报成 down, 而它们其实都是活的(2026-12-10 中枢实测: tailnet 节点呈现的 ED25519
主机键指纹 == 钉死指纹 ⇒ 同一台机器 ⇒ 观察通道在 tailnet 上直接跑通, rc=0)。

合同:
  1. **只在连接层失败时回落**(超时/无路由)。认证失败说明"对端在、只是不认这把钥匙"
     ⇒ ⇒ 换路也白搭 ⇒ ⇒ 不回落。
  2. 回落**不改身份口径**: 同一把钉死指纹照旧生效 ⇒ ⇒ 表写错 ⇒ ssh 直接拒 ⇒ fail-closed。
  3. 回落**要重试**: tailnet 路径对部分云 VPS 是抖的(同一台 hk-vm 手动连 3/3 通,
     采集那一轮却超时)⇒ ⇒ 单次尝试会把**可用**节点误判成 down ⇒ ⇒ 最多试 2 次。
  4. 没有 tailnet 对应节点的机器(bwg2)⇒ ⇒ 不回落, 只走公网那条。
  5. 回落必须**可见**(observation_transport)⇒ ⇒ 否则"数据其实是从中继打过去的"没人知道。
  6. 失败原因必须**精确**: 不许笼统写"两条路都不通"(那是不实描述)。
"""
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import collect

TIMEOUT_ERR = "ssh: connect to host 43.142.115.242 port 22: Operation timed out\n"
DENIED_ERR = "fleet-vps-observer@43.142.115.242: Permission denied (publickey).\n"
GOOD_OUT = "os=linux\nload1=0.1\n"


def completed(rc=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(args=["ssh"], returncode=rc, stdout=stdout, stderr=stderr)


def recorder(box, rc=0, stdout="", stderr=""):
    def fake_run(profile, *, alias, address, user, command, deadline, port=22, source=None):
        box.append(address)
        return completed(rc, stdout=stdout, stderr=stderr)
    return fake_run


class VpsTailnetFallbackTest(unittest.TestCase):
    def test_connect_timeout_falls_back_to_tailnet(self):
        calls = []

        def fake_run(profile, *, alias, address, user, command, deadline, port=22, source=None):
            calls.append(address)
            if address == "43.142.115.242":
                return completed(255, stderr=TIMEOUT_ERR)
            return completed(0, stdout=GOOD_OUT)

        with patch.object(collect, "_run_fixed_observer", side_effect=fake_run), \
             patch.object(collect, "parse_vps_observer", return_value={"os": "linux"}):
            res = collect.probe_vps_observer({}, host_id="tencent-sh")
        self.assertEqual(res["state"], "up")
        self.assertEqual(res["observer_transport"], "tailnet")
        # 先公网后 tailnet, 且用的是 tailnet 对应节点的地址
        self.assertEqual(calls, ["43.142.115.242", "100.84.129.26"])

    def test_flaky_tailnet_path_is_retried(self):
        """tailnet 路径抖动(第一次超时、第二次通)⇒ ⇒ 不许把可用节点判成 down。"""
        calls = []

        def fake_run(profile, *, alias, address, user, command, deadline, port=22, source=None):
            calls.append(address)
            if address == "43.142.115.242":
                return completed(255, stderr=TIMEOUT_ERR)
            if calls.count("100.84.129.26") == 1:
                raise subprocess.TimeoutExpired("ssh", deadline)
            return completed(0, stdout=GOOD_OUT)

        with patch.object(collect, "_run_fixed_observer", side_effect=fake_run), \
             patch.object(collect, "parse_vps_observer", return_value={"os": "linux"}):
            res = collect.probe_vps_observer({}, host_id="tencent-sh")
        self.assertEqual(res["state"], "up")
        self.assertEqual(res["observer_transport"], "tailnet")
        self.assertEqual(calls, ["43.142.115.242", "100.84.129.26", "100.84.129.26"])

    def test_auth_failure_does_not_fall_back(self):
        calls = []
        with patch.object(collect, "_run_fixed_observer", side_effect=recorder(calls, 255, stderr=DENIED_ERR)):
            res = collect.probe_vps_observer({}, host_id="tencent-sh")
        self.assertEqual(res["state"], "noaccess")
        self.assertEqual(calls, ["43.142.115.242"])

    def test_both_paths_unreachable_is_down(self):
        calls = []
        with patch.object(collect, "_run_fixed_observer", side_effect=recorder(calls, 255, stderr=TIMEOUT_ERR)):
            res = collect.probe_vps_observer({}, host_id="tencent-sh")
        self.assertEqual(res["state"], "down")
        self.assertIn("tailnet 回落两次都超时", res["reason"])

    def test_tailnet_auth_rejection_reason_is_precise(self):
        """tailnet 回落被认证拒绝 ⇒ ⇒ 原因要点名"认证被拒", 不许说"路径不通"。"""
        calls = []

        def fake_run(profile, *, alias, address, user, command, deadline, port=22, source=None):
            calls.append(address)
            if address == "43.142.115.242":
                return completed(255, stderr=TIMEOUT_ERR)
            return completed(255, stderr=DENIED_ERR)

        with patch.object(collect, "_run_fixed_observer", side_effect=fake_run):
            res = collect.probe_vps_observer({}, host_id="tencent-sh")
        self.assertEqual(res["state"], "down")
        self.assertIn("认证被拒", res["reason"])

    def test_host_without_tailnet_peer_does_not_fall_back(self):
        """bwg2 没有 tailnet 对应节点(被墙 VPS)⇒ ⇒ 回落拿不到地址 ⇒ 只走公网那条。"""
        calls = []
        with patch.object(collect, "_run_fixed_observer", side_effect=recorder(calls, 255, stderr=TIMEOUT_ERR)):
            res = collect.probe_vps_observer({}, host_id="bwg2")
        self.assertEqual(res["state"], "down")
        self.assertEqual(calls, ["74.211.101.240"])
        self.assertIn("tailnet 无对应节点", res["reason"])

    def test_tailnet_table_is_consistent(self):
        for hid, addr in collect.VPS_OBSERVER_TAILNET_TARGETS.items():
            self.assertIn(hid, collect.VPS_OBSERVER_TARGETS)
            self.assertEqual(collect._vps_observer_tailnet_address(hid), addr)

    def test_unknown_host_has_no_tailnet_address(self):
        self.assertIsNone(collect._vps_observer_tailnet_address("nosuch-node"))


if __name__ == "__main__":
    unittest.main()
