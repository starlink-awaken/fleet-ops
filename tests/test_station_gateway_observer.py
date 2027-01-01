"""站网关可达性观测(§0.31 第三层的**第一步: 只记不报**)(2026-12-10, 台账 §0.43)。

背景:
  · §0.31 的三层告警治理, 第三层是「站网关本身不可达」⇒ ⇒ 它的价值在于**区分
    「站断了」与「站里这一批机器坏了」**⇒ ⇒ 不是「多报一次」。
  · ⚠ 口径未定就不能上告警: ICMP 可能被禁、TCP 端口可能关 ⇒ ⇒ 判据选错 = 全站假 down
    ⇒ ⇒ 与 §0.32 刚闭合的 launchd 假 down 教训同族 ⇒ ⇒ **先只观测 24 小时**,
    统计两种候选口径的命中率与抖动, 之后再定判据。

契约(本用例集逐条钉住):
  ① **只记不报**: 脚本不得调用 notify, 不得写 alerts.json ⇒ ⇒ 样本里恒有 "alert": false。
  ② **fail-closed**: 探针工具缺失 ⇒ ⇒ 记 "unavailable", **绝不记成 "ok"**
    (读不到 ≠ 正常)。
  ③ **站网关地址取自仓内真源**: 192.168.77.1(tools/lab-egress-guard.sh 的 MAIN_GW 与
    tools/onboard-unit-linux.sh 的 GATEWAY 默认值)⇒ ⇒ 三处必须一致, 否则 CI 红。
    ⚠ 2026-12-10 实测: **192.168.77.2 不是网关**, 它是 infer-01 的第二块网卡地址
    (en10)⇒ ⇒ 它**不回 ICMP 但回 TCP/22** ⇒ ⇒ 拿它当判据必然误报。
  ④ POSIX sh, 无 tab, `sh -n` 通过。

用例 hermetic: 只读仓内文件 + 用**假 PATH**跑脚本(把 ping/nc 藏起来 ⇒ ⇒ 验证 fail-closed),
不碰真实机器状态; 真实采样只在部署到中枢后由 cron 跑。
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "hosts" / "unit-mac-03" / "bin" / "station-gateway-observer.sh"
EGRESS_GUARD = REPO / "tools" / "lab-egress-guard.sh"
ONBOARD = REPO / "tools" / "onboard-unit-linux.sh"


def run_script(env_extra=None, args=()):
    env = dict(os.environ)
    env.update(env_extra or {})
    # ⚠ stdin 断开 + timeout(台账 §0.53): 跑仓内脚本的测试**不许**让子进程继承终端 stdin
    #   ⇒ ⇒ 否则脚本一读 stdin 就永久阻塞 ⇒ ⇒ 整轮单测挂死(CI 里看不出来, 因为那边是 /dev/null)。
    return subprocess.run(["/bin/sh", str(SCRIPT), *args],
                          capture_output=True, text=True, env=env,
                          stdin=subprocess.DEVNULL, timeout=60)


class GatewayAddressIsSingleSource(unittest.TestCase):
    """③ 站网关地址必须与仓内另外两处真源一致。"""

    def test_matches_egress_guard(self):
        text = EGRESS_GUARD.read_text(encoding="utf-8")
        m = re.search(r'^MAIN_GW=([0-9.]+)', text, re.M)
        self.assertIsNotNone(m, "lab-egress-guard.sh 里找不到 MAIN_GW")
        self.assertIn(m.group(1), SCRIPT.read_text(encoding="utf-8"))

    def test_matches_onboard_default(self):
        text = ONBOARD.read_text(encoding="utf-8")
        m = re.search(r'^GATEWAY="([0-9.]+)"', text, re.M)
        self.assertIsNotNone(m, "onboard-unit-linux.sh 里找不到 GATEWAY 默认值")
        self.assertIn(m.group(1), SCRIPT.read_text(encoding="utf-8"))

    def test_dot_two_is_not_used_as_gateway(self):
        """⚠ 192.168.77.2 是 infer-01 的第二块网卡, 不是网关 ⇒ ⇒ 不得拿它当判据。

        只看**可执行部分** —— 注释里提到 .2 是为了记录「它为什么不是网关」,
        那正是契约的说明, 不是违规。
        """
        code = "\n".join(line for line in SCRIPT.read_text(encoding="utf-8").splitlines()
                         if not line.lstrip().startswith("#"))
        self.assertNotIn("192.168.77.2", code)


class NeverAlerts(unittest.TestCase):
    """① 只记不报。"""

    def test_no_notify_call(self):
        # 只看**可执行部分**: 注释里出现 "notify" 是说明「本脚本不调用 notify」,
        # 那正是契约的表述, 不是违规 ⇒ ⇒ 断言要落在去掉注释后的代码上。
        code = "\n".join(line for line in SCRIPT.read_text(encoding="utf-8").splitlines()
                         if not line.lstrip().startswith("#"))
        self.assertNotIn("notify", code)
        self.assertNotIn("alerts.json", code)

    def test_sample_declares_no_alert(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            env = {"HOME": str(home), "STATION_PING": "/nonexistent/ping",
                   "STATION_NC": "/nonexistent/nc"}
            out = run_script(env)
            self.assertEqual(out.returncode, 0, out.stderr)
            sample = json.loads(out.stdout.strip())
            self.assertIs(sample["alert"], False)
            self.assertEqual(sample["gateway"], "192.168.77.1")


class FailClosed(unittest.TestCase):
    """② 探针缺失 ⇒ ⇒ 记 unavailable, 绝不记 ok。"""

    def test_missing_probes_are_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"HOME": tmp, "STATION_PING": "/nonexistent/ping",
                   "STATION_NC": "/nonexistent/nc"}
            out = run_script(env)
            self.assertEqual(out.returncode, 0, out.stderr)
            sample = json.loads(out.stdout.strip())
            self.assertEqual(sample["icmp"], "unavailable")
            self.assertEqual(sample["tcp443"], "unavailable")
            self.assertEqual(sample["tcp80"], "unavailable")

    def test_state_file_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"HOME": tmp, "STATION_PING": "/nonexistent/ping",
                   "STATION_NC": "/nonexistent/nc"}
            run_script(env)
            state = Path(tmp) / ".local" / "state" / "fleet-ops" / "station-gateway.jsonl"
            self.assertTrue(state.exists(), "样本没落盘 ⇒ ⇒ 观测等于没做")
            lines = state.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 1)
            json.loads(lines[0])


class IcmpMsIsJsonNumber(unittest.TestCase):
    """icmp_ms 必须是**裸数字**或 null(判据评估器要拿它算 p50/p95)。

    ⚠ 2026-12-10 实测踩过的两个坑, 都在这里钉住:
      ① icmp_ms 曾被写成**字符串** ⇒ ⇒ 统计静默变空;
      ② 抽取口径曾取到 **min 而不是 avg** ⇒ ⇒ `-c N` 时会系统性偏低(掩盖抖动)。
    """

    @staticmethod
    def _fake_ping(tmp: Path, stdout: str, rc: int = 0) -> str:
        p = tmp / "fake-ping"
        p.write_text(f"#!/bin/sh\nprintf '%s\\n' '{stdout}'\nexit {rc}\n", encoding="utf-8")
        p.chmod(0o755)
        return str(p)

    def _run(self, ping_stdout: str, ping_rc: int = 0):
        tmp = tempfile.mkdtemp()
        try:
            home = Path(tmp)
            ping = self._fake_ping(home, ping_stdout, ping_rc)
            env = {"HOME": str(home), "STATION_PING": ping, "STATION_NC": "/nonexistent/nc"}
            out = run_script(env)
            self.assertEqual(out.returncode, 0, out.stderr)
            return json.loads(out.stdout.strip())
        finally:
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)

    def test_rtt_is_bare_number(self):
        sample = self._run("round-trip min/avg/max/stddev = 0.894/0.894/0.894/0.000 ms")
        self.assertEqual(sample["icmp"], "ok")
        self.assertIsInstance(sample["icmp_ms"], (int, float),
                              f"icmp_ms 必须是数字, 实得 {sample['icmp_ms']!r}")
        self.assertAlmostEqual(sample["icmp_ms"], 0.894, places=3)

    def test_rtt_takes_avg_not_min(self):
        """② 取 avg 那一格, 不是 min ⇒ ⇒ 防 `-c N` 时系统性偏低。"""
        sample = self._run("round-trip min/avg/max/stddev = 0.111/0.222/0.333/0.444 ms")
        self.assertAlmostEqual(sample["icmp_ms"], 0.222, places=3)

    def test_malformed_rtt_is_null_not_dropped(self):
        """③ RTT 抽不出来 ⇒ ⇒ 写 null, **绝不能写出非法 JSON 把整行样本丢掉**。"""
        sample = self._run("round-trip min/avg/max/stddev = oops/0.222/0.333/0.444 ms")
        self.assertEqual(sample["icmp"], "ok")
        self.assertIsNone(sample["icmp_ms"])

    def test_nan_stddev_still_yields_rtt(self):
        """④ ⚠⚠⚥ 2026-12-10 15:45 **生产实测**: `-c 1` 时 macOS 的 stddev 槽位会打 `nan`。

        旧写法要求**四个**分量全数字 ⇒ ⇒ 整行抽不出 ⇒ ⇒ `icmp_ms` 记成 null
        ⇒ ⇒ 中枢 27 个样本里 6 个丢 RTT(22%)。
        ⇒ ⇒ 判据不受影响(只看 ok/fail/unavailable)⇒ ⇒ 但 §0.46「RTT 数值化」的口径
        必须在生产里真的兑现 ⇒ ⇒ 这里把 `nan` 形态钉住。
        """
        sample = self._run("round-trip min/avg/max/stddev = 0.829/0.829/0.829/nan ms")
        self.assertEqual(sample["icmp"], "ok")
        self.assertIsInstance(sample["icmp_ms"], (int, float),
                              f"icmp_ms 必须是数字, 实得 {sample['icmp_ms']!r}")
        self.assertAlmostEqual(sample["icmp_ms"], 0.829, places=3)

    def test_three_component_rtt_is_accepted(self):
        """⑤ 只有三个分量(没有 stddev)⇒ ⇒ 也照样抽得出 ⇒ ⇒ 别把口径写死。"""
        sample = self._run("round-trip min/avg/max = 0.111/0.222/0.333 ms")
        self.assertAlmostEqual(sample["icmp_ms"], 0.222, places=3)

    def test_ping_failure_is_fail_not_ok(self):
        sample = self._run("Request timeout for icmp_seq 0", ping_rc=1)
        self.assertEqual(sample["icmp"], "fail")
        self.assertIsNone(sample["icmp_ms"])


class ShellHygiene(unittest.TestCase):
    """④ POSIX sh、无 tab、语法可过。"""

    def test_syntax_ok(self):
        self.assertEqual(subprocess.run(["/bin/sh", "-n", str(SCRIPT)],
                                        capture_output=True).returncode, 0)

    def test_no_tabs(self):
        self.assertNotIn("\t", SCRIPT.read_text(encoding="utf-8"))

    def test_state_mode_reads_last_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"HOME": tmp, "STATION_PING": "/nonexistent/ping",
                   "STATION_NC": "/nonexistent/nc"}
            run_script(env)
            out = run_script(env, args=("--state",))
            self.assertEqual(out.returncode, 0, out.stderr)
            sample = json.loads(out.stdout.strip())
            self.assertEqual(sample["icmp"], "unavailable")


if __name__ == "__main__":
    unittest.main()
