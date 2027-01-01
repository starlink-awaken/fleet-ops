"""采集器 SSH 准入与超时可归因的离线合同。

覆盖 2026-12-03 的三项修复：
  1. 清单未声明 SSH 入口的机器不再被探测（此前产出永久假告警）
  2. 超时现场落盘（TimeoutExpired 的部分输出不再被丢弃）
  3. ServerAlive 让半开连接自己判死（不再挂满 40s 预算）

注：采集器随后又并入了「实验室网段直连/连接层重试」等在制品（prepare_lan_connect /
direct_lab_dial / ssh_connect_timed_out）。本合同不依赖那些符号：有则打桩，无则跳过，
因此同一份测试在两侧树上都能跑。
"""
import contextlib
import subprocess
import sys
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import collect


def host(hid="aly", **kw):
    base = {"id": hid, "zone": "cloud", "os": "linux", "status": "active",
            "ssh_alias": hid, "ssh_user": "root", "aliases": []}
    base.update(kw)
    return base


def completed(rc=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(args=["ssh"], returncode=rc, stdout=stdout, stderr=stderr)


OK_OUT = "os=linux\ncores=4\n"


@contextlib.contextmanager
def connect_prep_stubbed():
    """实验室网段直连准备属后续在制品，存在则打桩，不存在则跳过。"""
    names = [n for n in ("prepare_lan_connect", "direct_lab_dial") if hasattr(collect, n)]
    with contextlib.ExitStack() as stack:
        for name in names:
            stack.enter_context(patch.object(collect, name, return_value=None))
        yield


class SshAdmissionTest(unittest.TestCase):
    """清单未声明 SSH 入口 ⇒ 不该去连（判据同 ssh_config 生成器）。"""

    def test_host_without_ssh_entry_is_not_picked(self):
        h = host("nas")
        h.pop("ssh_user")
        h.pop("ssh_alias")
        self.assertIsNone(collect.pick_ssh_name(h))

    def test_host_with_ssh_entry_is_still_picked(self):
        self.assertEqual(collect.pick_ssh_name(host("aly"), resolves=lambda n: True), "aly")
        # ssh_alias 优先
        self.assertEqual(
            collect.pick_ssh_name(host("aly", ssh_alias="aliyun"), resolves=lambda n: True),
            "aliyun")
        # ssh_alias 不可解析时按候选顺序回退到 id
        self.assertEqual(
            collect.pick_ssh_name(host("aly", ssh_alias="aliyun"), resolves=lambda n: n != "aliyun"),
            "aly")

    def test_probe_skips_host_without_ssh_entry(self):
        h = host("mbp-5-rex")
        h.pop("ssh_user")
        h.pop("ssh_alias")
        res = collect.probe_host(h, "control-01", False)
        self.assertEqual(res["state"], "skipped")
        self.assertIn("清单未声明 SSH 入口", res["reason"])

    def test_probe_skips_unresolvable_host_with_distinct_reason(self):
        h = host("ghost")
        with patch.object(collect, "pick_ssh_name", return_value=None):
            res = collect.probe_host(h, "control-01", False)
        self.assertEqual(res["state"], "skipped")
        self.assertIn("无路由", res["reason"])


class TimeoutTraceTest(unittest.TestCase):
    """超时现场必须落盘, 否则现场只剩"超时"两个字。"""

    def test_timeout_writes_partial_output_to_trace_log(self):
        """超时现场必须落盘, 否则现场只剩"超时"两个字。"""
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with connect_prep_stubbed(), \
                 patch.object(collect, "state_dir", return_value=state), \
                 patch.object(collect, "_PROBE_TRACE", True), \
                 patch.object(collect, "pick_ssh_name", return_value="aly"), \
                 patch.object(collect.subprocess, "run",
                              side_effect=subprocess.TimeoutExpired("ssh", 40,
                                                                   output=b"os=linux\ncores=4\n",
                                                                   stderr=b"ssh: banner exchange failed\n")) as run:
                res = collect.probe_host(host("aly"), "control-01", False)
            # ⚠ 2026-12-10 起: 超时**且已经吐出指标** ⇒ 对端是活的, 只是没跑完
            #   ⇒ 判 up + 部分覆盖(不再是 down)。事故依据见 tools/collect.py
            #   的 _partial_probe_result 注释(4 台活机器被误判 down)。
            self.assertEqual(res["state"], "up")
            self.assertTrue(res["probe_partial"])
            self.assertEqual(res["observation_result"], "partial")
            log = (state / "probe-timeout.log").read_text()
            self.assertIn("name=aly", log)
            self.assertIn("banner exchange failed", log)
            # 远端脚本挂死不重试 —— 不给已吃力的机器加倍负载
            self.assertEqual(run.call_count, 1)

    def test_timeout_without_any_output_stays_down(self):
        """连 os= 都没吐出来 ⇒ 没有证据证明对端活着 ⇒ 仍判 down(fail-closed)。"""
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with connect_prep_stubbed(), \
                 patch.object(collect, "state_dir", return_value=state), \
                 patch.object(collect, "_PROBE_TRACE", True), \
                 patch.object(collect, "pick_ssh_name", return_value="aly"), \
                 patch.object(collect.subprocess, "run",
                              side_effect=subprocess.TimeoutExpired("ssh", 40,
                                                                   output=b"",
                                                                   stderr=b"ssh: connect to host 10.0.0.1 port 22: Operation timed out\n")):
                res = collect.probe_host(host("aly"), "control-01", False)
            self.assertEqual(res["state"], "down")
            self.assertEqual(res["observation_result"], "timeout")
            self.assertNotIn("probe_partial", res)

    def test_trace_is_off_when_not_running_as_main(self):
        self.assertFalse(collect._PROBE_TRACE)

    def test_server_not_responding_counts_as_connect_timeout(self):
        """ServerAlive 判死的报错要按连接层超时处理, 否则半开连接失去重试机会。

        连接层超时判定函数属采集器后续在制品，尚未合入时本条跳过。
        """
        if not hasattr(collect, "ssh_connect_timed_out"):
            self.skipTest("连接层超时判定尚未合入")
        self.assertTrue(collect.ssh_connect_timed_out("Timeout, server not responding."))
        self.assertTrue(collect.ssh_connect_timed_out("ssh: connect to host x port 22: Operation timed out"))
        self.assertFalse(collect.ssh_connect_timed_out("Permission denied (publickey)."))


class ServerAliveTest(unittest.TestCase):
    """半开连接要能自己判死, 而不是挂满 40s 预算。"""

    def test_ssh_command_carries_server_alive_options(self):
        with connect_prep_stubbed(), \
             patch.object(collect, "pick_ssh_name", return_value="aly"), \
             patch.object(collect.subprocess, "run", return_value=completed(0, stdout=OK_OUT)) as run:
            collect.probe_host(host("aly"), "control-01", False)
        argv = run.call_args.args[0]
        self.assertIn(f"ServerAliveInterval={collect.SSH_ALIVE_INTERVAL_S}", argv)
        self.assertIn(f"ServerAliveCountMax={collect.SSH_ALIVE_COUNT_MAX}", argv)
        # 判死窗口必须明显小于外层 40s 预算, 否则加了也没用
        self.assertLess(collect.SSH_ALIVE_INTERVAL_S * collect.SSH_ALIVE_COUNT_MAX, 40)


if __name__ == "__main__":
    unittest.main()
