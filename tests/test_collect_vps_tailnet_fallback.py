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
  7. ⚠⚠⚥ 2026-12-11(台账 §0.73)新增: 回落也失败时, 采集器会用 **控制面**的
     `tailscale ping` 判「节点还活着吗」⇒ ⇒ pong ⇒ ⇒ 归「中继路径不可达」(不是宕机)。
     ⇒ ⇒ **本文件的所有用例都必须把 ping 接管住** ⇒ ⇒ 否则单测会去**真机**上 ping
     (违反本仓 hermetic 纪律)⇒ ⇒ 而且真机 ping 成功会把「回落超时」的断言打翻。
     ⇒ ⇒ 替身取「**判不出来**」(不是「已死」)⇒ ⇒ 回落超时的原有断言一字不改地继续成立。
"""
import subprocess
import sys
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import collect

TIMEOUT_ERR = "ssh: connect to host 43.142.115.242 port 22: Operation timed out\n"
DENIED_ERR = "fleet-vps-observer@43.142.115.242: Permission denied (publickey).\n"
GOOD_OUT = "os=linux\nload1=0.1\n"


def completed(rc=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(args=["ssh"], returncode=rc, stdout=stdout, stderr=stderr)


def ping_unknown():
    """tailscale ping 的替身: **判不出来**(既不是「在线」也不是「已死」)。

    ⚠ 取「判不出来」而不是「已死」⇒ ⇒ 回落超时的原有断言(原因文案)一字不改地继续成立;
      「在线」那一支由 tests/test_collect_relay_unreachable.py 单独钉住。
    """
    return subprocess.CompletedProcess(args=["tailscale", "ping"], returncode=1,
                                      stdout='ping "100.84.129.26" timed out\nno reply\n',
                                      stderr="")


class _PingStubbed(unittest.TestCase):
    """⚠ hermetic: tailscale ping 必须被接管住(台账 §0.73 新增的调用点)。"""

    def setUp(self):
        p = patch.object(collect, "_run_tailscale_ping", return_value=ping_unknown())
        p.start()
        self.addCleanup(p.stop)


def recorder(box, rc=0, stdout="", stderr=""):
    def fake_run(profile, *, alias, address, user, command, deadline, port=22, source=None,
                 connect_timeout=5):
        box.append(address)
        return completed(rc, stdout=stdout, stderr=stderr)
    return fake_run


class VpsTailnetFallbackTest(_PingStubbed):
    def test_connect_timeout_falls_back_to_tailnet(self):
        calls = []

        def fake_run(profile, *, alias, address, user, command, deadline, port=22, source=None,
                 connect_timeout=5):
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

        def fake_run(profile, *, alias, address, user, command, deadline, port=22, source=None,
                 connect_timeout=5):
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

        def fake_run(profile, *, alias, address, user, command, deadline, port=22, source=None,
                 connect_timeout=5):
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

    def test_public_subprocess_timeout_also_falls_back_to_tailnet(self):
        """公网撞 deadline 超时(TimeoutExpired, reply=None)也必须走 tailnet 回落，不能跳过。"""
        calls = []

        def fake_run(profile, *, alias, address, user, command, deadline, port=22, source=None,
                     connect_timeout=5):
            calls.append(address)
            if address == "43.142.115.242":
                raise subprocess.TimeoutExpired("ssh", deadline)
            return completed(0, stdout=GOOD_OUT)

        with patch.object(collect, "_run_fixed_observer", side_effect=fake_run), \
             patch.object(collect, "parse_vps_observer", return_value={"os": "linux"}):
            res = collect.probe_vps_observer({}, host_id="tencent-sh")
        self.assertEqual(res["state"], "up")
        self.assertEqual(res["observer_transport"], "tailnet")
        self.assertEqual(calls, ["43.142.115.242", "100.84.129.26"])

    def test_public_deadline_uses_measured_budget_and_no_peer_reason_precise(self):
        self.assertGreaterEqual(collect.VPS_PUBLIC_DEADLINE, 30)
        seen = {}

        def fake_run(profile, *, alias, address, user, command, deadline, port=22, source=None,
                     connect_timeout=5):
            seen["deadline"] = deadline
            raise subprocess.TimeoutExpired("ssh", deadline)

        with patch.object(collect, "_run_fixed_observer", side_effect=fake_run):
            res = collect.probe_vps_observer({}, host_id="bwg2")
        self.assertEqual(seen["deadline"], collect.VPS_PUBLIC_DEADLINE)
        self.assertEqual(res["state"], "down")
        self.assertEqual(res["observation_result"], "timeout")
        self.assertIn("tailnet 无对应节点", res["reason"])
        self.assertIn(str(collect.VPS_PUBLIC_DEADLINE), res["reason"])

    def test_tailnet_table_is_consistent(self):
        for hid, addr in collect.VPS_OBSERVER_TAILNET_TARGETS.items():
            self.assertIn(hid, collect.VPS_OBSERVER_TARGETS)
            self.assertEqual(collect._vps_observer_tailnet_address(hid), addr)

    def test_unknown_host_has_no_tailnet_address(self):
        self.assertIsNone(collect._vps_observer_tailnet_address("nosuch-node"))


class VpsTailnetBudgetTest(_PingStubbed):
    """⚠⚠⚥ 2026-12-10 22:4x 实测: 云 VPS 的 tailnet 路径是 **DERP 中继**的。

    握手(banner exchange)要 10~13s, 探针本身最慢一次跑到 45s
    ⇒⇒ 回落通道原来的 ConnectTimeout=5 / deadline=12 ⇒⇒ **每一次回落都超时**
    ⇒⇒ 4 台活着的 VPS 被报成 down。
    ⇒⇒ 预算必须按实测给; 且**握手超时**与**探针没跑完**必须分开写原因。
    """

    def test_tailnet_fallback_uses_measured_budget(self):
        """回落必须用实测预算(ConnectTimeout=20 / deadline=60), 不许用 5s/12s。"""
        seen = {}

        def fake_run(profile, *, alias, address, user, command, deadline, port=22, source=None,
                     connect_timeout=5):
            if address == "43.142.115.242":
                return completed(255, stderr=TIMEOUT_ERR)
            seen["deadline"] = deadline
            seen["connect_timeout"] = connect_timeout
            return completed(0, stdout=GOOD_OUT)

        with patch.object(collect, "_run_fixed_observer", side_effect=fake_run), \
             patch.object(collect, "parse_vps_observer", return_value={"os": "linux"}):
            res = collect.probe_vps_observer({}, host_id="tencent-sh")
        self.assertEqual(res["state"], "up")
        self.assertEqual(seen["deadline"], 60, "回落的总预算必须覆盖实测最慢的 45s 探针")
        self.assertEqual(seen["connect_timeout"], 20, "握手预算必须覆盖实测的 13s banner 交换")

    def test_budget_constants_are_not_shrunk_back(self):
        """预算常量必须常量化且不得回落到 5s/12s 那种「按本地机房直觉」的值。"""
        self.assertGreaterEqual(collect.VPS_TAILNET_CONNECT_TIMEOUT, 20)
        self.assertGreaterEqual(collect.VPS_TAILNET_DEADLINE, 60)

    def test_banner_exchange_timeout_has_its_own_reason(self):
        """握手阶段超时 ⇒ 原因要点名「握手阶段」, 不许混成「路径不通」。

        ⚠ 用**真实**的 ssh 输出形状(两行): 第一行是 banner 超时, 第二行是
        「Connection to <ip> port 22 timed out」⇒⇒ ssh_failure() 取最后一条
        ⇒⇒ 归一化后 banner 这层信息会丢 ⇒⇒ 必须从原始 stderr 认。
        """
        banner_err = ("Connection timed out during banner exchange\n"
                      "Connection to 100.84.129.26 port 22 timed out\n")

        def fake_run(profile, *, alias, address, user, command, deadline, port=22, source=None,
                     connect_timeout=5):
            if address == "43.142.115.242":
                return completed(255, stderr=TIMEOUT_ERR)
            return completed(255, stderr=banner_err)

        with patch.object(collect, "_run_fixed_observer", side_effect=fake_run):
            res = collect.probe_vps_observer({}, host_id="tencent-sh")
        self.assertEqual(res["state"], "down")
        self.assertIn("握手阶段", res["reason"])
        self.assertNotIn("回落两次都超时", res["reason"])

    def test_probe_not_finished_keeps_timeout_reason(self):
        """连上了但探针没在预算内跑完 ⇒ 仍是「回落两次都超时」这一类。"""

        def fake_run(profile, *, alias, address, user, command, deadline, port=22, source=None,
                     connect_timeout=5):
            if address == "43.142.115.242":
                return completed(255, stderr=TIMEOUT_ERR)
            raise subprocess.TimeoutExpired("ssh", deadline)

        with patch.object(collect, "_run_fixed_observer", side_effect=fake_run):
            res = collect.probe_vps_observer({}, host_id="tencent-sh")
        self.assertEqual(res["state"], "down")
        self.assertIn("tailnet 回落两次都超时", res["reason"])


if __name__ == "__main__":
    unittest.main()
