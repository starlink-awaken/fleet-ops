"""「**中继路径不可达 ≠ 机器宕机**」的判据与归因(2026-12-11, 台账 §0.69 §三 ③ / §0.73)。

背景(全部实测):
  · §0.69: `aly` / `bj-aly` 两台云 VPS 观测不到 ⇒ ⇒ 逐层排除后断在**跨区 DERP 互连**那一跳
    ⇒⇒ 机器**活着** —— 实测(2026-12-11 00:0x 中枢侧):
        `tailscale ping 100.103.168.72` → `pong from cloud-vps-05 via DERP(iad) in 219ms`
        `tailscale ping 100.105.22.93` → `pong from cloud-vps-04 via DERP(nue) in 682ms`
    而同一时刻这两台的 TCP 22 都不通 ⇒⇒ 断的是 SSH **数据面**, 不是机器。
  · 但采集面喊的是「不可达」⇒ ⇒ 喊错方向 ⇒ ⇒ 值班的人会去查电、查机器。
  · 用户裁决(2026-12-10):「完成所有遗留项, 需要我决策的, 你做好全面评估, 并按照最优方案执行」
    ⇒⇒ 落 §0.69 §三 的方案③: **采集面显式标注「中继不可达 ≠ 宕机」**。

合同(本文件逐条钉住):
  1. **判据是证据, 不是名单**: `tailscale ping` 有 pong ⇒⇒ 节点在线 ⇒⇒ 归「路径不可达」。
     (名单会腐; 证据不会。)
  2. **读不到 ≠ 没有**: ping 跑不起来 / 输出看不懂 / 全部超时 ⇒⇒ 判「不知道」
     ⇒⇒ 不许据此说节点在线, 也不许据此说节点死了 ⇒⇒ 保持 fail-closed(照旧报失联)。
  3. **不许多花**: tailnet 回落到**成功**时根本不该 ping(每轮多一次子进程就是浪费)。
  4. **文案必须换方向**: 单机 reach 键不许喊「不可达」⇒⇒ 喊「中继路径不可达(节点在线)」。
  5. **域级键也要点名**: 「节点在线但数据面不通」那一类**单独点名** ⇒⇒ 不许混进「网段断电」。
  6. **状态词表不许变**: state 仍是 down(我们**确实**采不到它)⇒⇒ 看板/告警口径不漂移;
     区分靠 `observation_result`(与既有的 `profile_invalid` 同机制)。

用例 hermetic: 全部用替身接管 ssh 与 tailscale ping ⇒⇒ 不连任何真机、不读任何真机状态。
"""
import os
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
import collect  # noqa: E402

TIMEOUT_ERR = "ssh: connect to host 47.253.89.56 port 22: Operation timed out\n"
BANNER_ERR = ("ssh: connect to host 100.103.168.72 port 22: Connection timed out during "
              "banner exchange\nssh: connect to host 100.103.168.72 port 22: timed out\n")
GOOD_OUT = "os=linux\nload1=0.1\n"

PONG = "pong from cloud-vps-05 (100.103.168.72) via DERP(iad) in 219ms\n"
NO_PEER = "no matching peer\n"
GARBAGE = "something entirely unexpected\n"


def completed(rc=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(args=["ssh"], returncode=rc, stdout=stdout, stderr=stderr)


def ping_result(stdout="", stderr="", rc=0):
    return subprocess.CompletedProcess(args=["tailscale", "ping"], returncode=rc,
                                      stdout=stdout, stderr=stderr)


class TailnetLivenessProbe(unittest.TestCase):
    """合同 1 / 2: ping 的三种读数必须分成三种判据。"""

    def test_pong_means_alive(self):
        with patch.object(collect, "_run_tailscale_ping", return_value=ping_result(stdout=PONG)):
            alive, detail = collect.tailnet_node_alive("100.103.168.72")
        self.assertTrue(alive)
        self.assertIn("DERP(iad)", detail)

    def test_no_matching_peer_means_gone(self):
        with patch.object(collect, "_run_tailscale_ping", return_value=ping_result(stdout=NO_PEER)):
            alive, _ = collect.tailnet_node_alive("100.64.255.254")
        self.assertIs(alive, False)

    def test_unreadable_output_is_unknown_not_dead(self):
        """⚠ 读不到 ≠ 没有 ⇒⇒ 判「不知道」, **不许**当成「节点已死」。"""
        with patch.object(collect, "_run_tailscale_ping", return_value=ping_result(stdout=GARBAGE)):
            alive, _ = collect.tailnet_node_alive("100.103.168.72")
        self.assertIs(alive, None)

    def test_all_pings_timed_out_is_unknown(self):
        """全部超时(既可能是机器挂了, 也可能是中继路径断了)⇒⇒ 判「不知道」。"""
        with patch.object(collect, "_run_tailscale_ping",
                          return_value=ping_result(stdout='ping "1.2.3.4" timed out\nno reply\n')):
            alive, _ = collect.tailnet_node_alive("1.2.3.4")
        self.assertIs(alive, None)

    def test_ping_timeout_is_unknown(self):
        with patch.object(collect, "_run_tailscale_ping",
                          side_effect=subprocess.TimeoutExpired(cmd="tailscale", timeout=18)):
            alive, detail = collect.tailnet_node_alive("100.103.168.72")
        self.assertIs(alive, None)
        self.assertIn("超时", detail)

    def test_missing_binary_is_unknown(self):
        with patch.object(collect, "_run_tailscale_ping", side_effect=OSError("没有 tailscale")):
            alive, detail = collect.tailnet_node_alive("100.103.168.72")
        self.assertIs(alive, None)
        self.assertIn("tailscale", detail)

    def test_no_address_is_unknown(self):
        alive, _ = collect.tailnet_node_alive(None)
        self.assertIs(alive, None)


def _ssh_always_timeout(profile, *, alias, address, user, command, deadline, port=22, source=None,
                        connect_timeout=5):
    """直连与 tailnet 两条路都在**连接层**失败 ⇒⇒ 回落 kind = timeout。"""
    return completed(255, stderr=TIMEOUT_ERR)


class TailnetSocketResolution(unittest.TestCase):
    """⚠⚠⚥ socket 路径必须**显式**解析(台账 §0.74)。

    实测事故(2026-12-11 00:2x, 中枢): 中枢的 tailscaled 跑在
    `/var/run/tailscale.brew.sock`, 而 CLI 默认去找 `/var/run/tailscaled.socket`(不存在)
    ⇒⇒ 交互式 ssh 里能通(`~/.zshrc` 里有 alias)⇒⇒ **cron 非交互环境拿不到 alias**
    ⇒⇒ tailscale ping 连不上 daemon ⇒⇒ 判据静默退化成「不知道」⇒⇒ 整个归因失效。

    ⇒⇒ 所以: 环境变量优先, 再按候选清单取第一个**真实存在且是 socket**的;
      一个都没有 ⇒ 用 CLI 自己的默认值(让 CLI 自己报错, 由上层判「不知道」)。
    """

    def _make_socket(self, path):
        import socket as _socket
        s = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        s.bind(str(path))
        self.addCleanup(s.close)
        return path

    def test_env_var_wins(self):
        with patch.dict(os.environ, {"TAILSCALE_SOCKET": "/tmp/explicit.sock"}):
            self.assertEqual(collect._tailscale_socket(), "/tmp/explicit.sock")

    def test_existing_socket_is_picked(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = self._make_socket(Path(tmp) / "tailscaled.sock")
            with patch.object(collect, "TAILSCALE_SOCKET_CANDIDATES", (str(sock_path),)):
                self.assertEqual(collect._tailscale_socket(), str(sock_path))

    def test_non_socket_file_is_not_picked(self):
        """⚠ 普通文件**不是** socket ⇒ ⇒ 不许拿它当 socket(连不上 daemon)。"""
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            plain = Path(tmp) / "not-a-socket"
            plain.write_text("x")
            with patch.object(collect, "TAILSCALE_SOCKET_CANDIDATES", (str(plain),)):
                self.assertIsNone(collect._tailscale_socket())

    def test_nothing_available_is_none(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TAILSCALE_SOCKET", None)
            with patch.object(collect, "TAILSCALE_SOCKET_CANDIDATES", ("/nope/x.sock",)):
                self.assertIsNone(collect._tailscale_socket())

    def test_ping_command_carries_the_socket(self):
        """socket 必须**进命令行** ⇒ ⇒ cron 里才连得上 daemon。"""
        with patch.object(collect, "_tailscale_socket", return_value="/var/run/tailscale.brew.sock"), \
             patch.object(collect, "_tailscale_bin", return_value="/opt/homebrew/bin/tailscale"), \
             patch.object(collect.subprocess, "run",
                          return_value=ping_result(stdout=PONG)) as run:
            collect.tailnet_node_alive("100.103.168.72")
        cmd = run.call_args.args[0]
        self.assertIn("--socket", cmd)
        self.assertIn("/var/run/tailscale.brew.sock", cmd)


class RelayUnreachableAttribution(unittest.TestCase):
    """合同 1 / 2 / 3 / 6: 回落失败后用 ping 判「节点还活着吗」。

    2026-12-30 订正：原用例写死 host_id="aly"，但 aly 的 tailnet 回落地址已于 2026-12-22
    因重装后 tailscaled 未运行而移除，导致本类 3 条用例在上游持续失败（回落未触发）。
    改用仍在 VPS_OBSERVER_TAILNET_TARGETS 中的 hk-vm（公网/tailnet 双地址），断言语义不变。
    """

    def test_pong_after_tailnet_timeout_marks_relay_unreachable(self):
        with patch.object(collect, "_run_fixed_observer", side_effect=_ssh_always_timeout), \
             patch.object(collect, "_run_tailscale_ping", return_value=ping_result(stdout=PONG)) as ping:
            res = collect.probe_vps_observer({}, host_id="hk-vm")
        self.assertEqual(res["state"], "down")
        self.assertEqual(res["observation_result"], "relay_unreachable")
        self.assertTrue(res["relay_unreachable"])
        self.assertIn("节点**在线**", res["reason"])
        self.assertIn("不是机器宕机", res["reason"])
        # ping 必须打到**该机自己的** tailnet 地址
        self.assertTrue(ping.called)

    def test_banner_stage_timeout_also_counts(self):
        """握手阶段超时(§0.68 的 kind=banner)⇒⇒ 同样要判存活, 不许漏。"""
        def fake_run(profile, *, alias, address, user, command, deadline, port=22, source=None,
                     connect_timeout=5):
            return completed(255, stderr=BANNER_ERR if address.startswith("100.") else TIMEOUT_ERR)
        with patch.object(collect, "_run_fixed_observer", side_effect=fake_run), \
             patch.object(collect, "_run_tailscale_ping", return_value=ping_result(stdout=PONG)):
            res = collect.probe_vps_observer({}, host_id="hk-vm")
        self.assertEqual(res.get("observation_result"), "relay_unreachable")

    def test_no_pong_keeps_plain_down(self):
        """tailnet 里**根本没有**这个节点 ⇒⇒ 照旧报失联(不许说「路径不可达」)。"""
        with patch.object(collect, "_run_fixed_observer", side_effect=_ssh_always_timeout), \
             patch.object(collect, "_run_tailscale_ping", return_value=ping_result(stdout=NO_PEER)):
            res = collect.probe_vps_observer({}, host_id="hk-vm")
        self.assertEqual(res["state"], "down")
        self.assertNotEqual(res.get("observation_result"), "relay_unreachable")

    def test_unknown_ping_keeps_plain_down(self):
        """⚠ 判不出来 ⇒⇒ 保持 fail-closed(照旧报失联)⇒⇒ 不许拿「不知道」当「在线」。"""
        with patch.object(collect, "_run_fixed_observer", side_effect=_ssh_always_timeout), \
             patch.object(collect, "_run_tailscale_ping", return_value=ping_result(stdout=GARBAGE)):
            res = collect.probe_vps_observer({}, host_id="hk-vm")
        self.assertEqual(res["state"], "down")
        self.assertNotEqual(res.get("observation_result"), "relay_unreachable")

    def test_successful_fallback_does_not_ping(self):
        """合同 3: 回落成功 ⇒⇒ 根本不该 ping(每轮多一次子进程就是浪费)。"""
        def fake_run(profile, *, alias, address, user, command, deadline, port=22, source=None,
                     connect_timeout=5):
            if address == collect._vps_observer_target("hk-vm")[0]:
                return completed(255, stderr=TIMEOUT_ERR)
            return completed(0, stdout=GOOD_OUT)
        with patch.object(collect, "_run_fixed_observer", side_effect=fake_run), \
             patch.object(collect, "parse_vps_observer", return_value={"os": "linux"}), \
             patch.object(collect, "_run_tailscale_ping") as ping:
            res = collect.probe_vps_observer({}, host_id="hk-vm")
        self.assertEqual(res["state"], "up")
        ping.assert_not_called()

    def test_relay_unreachable_is_not_refusal(self):
        """拒收(本地配置/契约问题)与中继路径不可达是**两类** ⇒⇒ 不许混。"""
        relay = {"state": "down", "observation_result": "relay_unreachable"}
        refusal = {"state": "noaccess", "observation_result": "profile_invalid"}
        self.assertTrue(collect._is_relay_unreachable(relay))
        self.assertFalse(collect._is_refusal(relay))
        self.assertFalse(collect._is_relay_unreachable(refusal))
        self.assertTrue(collect._is_refusal(refusal))


class AlertWording(unittest.TestCase):
    """合同 4: 单机 reach 键的文案必须换方向。"""

    def test_relay_unreachable_is_not_called_unreachable(self):
        res = {"state": "down", "observation_result": "relay_unreachable"}
        what = collect.reach_alert_what(res)
        self.assertNotEqual(what, "不可达")
        self.assertIn("中继路径不可达", what)
        self.assertIn("节点在线", what)

    def test_plain_down_still_says_unreachable(self):
        self.assertEqual(collect.reach_alert_what({"state": "down"}), "不可达")

    def test_noaccess_still_says_cannot_collect(self):
        self.assertEqual(collect.reach_alert_what({"state": "noaccess"}), "无法采集(对端有响应)")


class ZoneOutageAttribution(unittest.TestCase):
    """合同 5: 域级键要单独点名「节点在线但数据面不通」。"""

    # 阈值组: 与仓内现有口径一致(§0.31 第一层: 失联数 ≥ min_down **且** 失联率 ≥ min_ratio)
    THR = {"zone_outage": {"min_down": 2, "min_ratio": 50}}

    def _hosts(self):
        return [{"id": "aly", "zone": "cloud", "status": "active"},
                {"id": "bj-aly", "zone": "cloud", "status": "active"},
                {"id": "hk-vm", "zone": "cloud", "status": "active"}]

    def test_zone_outages_separates_relay_blocked(self):
        results = [
            {"state": "down", "observation_result": "relay_unreachable"},
            {"state": "down", "observation_result": "relay_unreachable"},
            {"state": "up"},
        ]
        out = collect.zone_outages(self._hosts(), results, self.THR)
        row = out.get("cloud")
        self.assertIsNotNone(row)
        self.assertEqual(row["relay_blocked"], ["aly", "bj-aly"])
        self.assertEqual(row["relay_blocked_count"], 2)

    def test_zone_message_names_the_relay_class(self):
        results = [
            {"state": "down", "observation_result": "relay_unreachable"},
            {"state": "down", "observation_result": "relay_unreachable"},
            {"state": "up"},
        ]
        row = collect.zone_outages(self._hosts(), results, self.THR)["cloud"]
        msg = collect.zone_outage_message("cloud", row)
        self.assertIn("节点在线", msg)
        self.assertIn("aly", msg)

    def test_all_relay_blocked_does_not_claim_grid_power(self):
        """⚠ 全员都是「路径不可达」⇒⇒ 不许喊「网段断电/出口故障」(那是查电的方向)。"""
        hosts = [{"id": h, "zone": "cloud", "status": "active"}
                 for h in ("aly", "bj-aly", "hk-vm")]
        results = [{"state": "down", "observation_result": "relay_unreachable"} for _ in hosts]
        row = collect.zone_outages(hosts, results, self.THR)["cloud"]
        msg = collect.zone_outage_message("cloud", row)
        self.assertNotIn("网段断电", msg)
        self.assertIn("节点在线", msg)


if __name__ == "__main__":
    unittest.main()
