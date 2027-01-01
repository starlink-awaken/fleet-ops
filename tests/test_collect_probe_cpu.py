"""探针的 CPU 采集不许吃光 40s 共享预算(2026-12-11, 台账 §0.92)。

事故(全部实测):
  · 2026-12-11 在 MBP 上实测 `/usr/bin/top -l 2 -n 0 -s 1` 要 **40.79s**(连 `top -l 1` 也一样)
    ⇒⇒ 整段远端脚本只有 **40s 共享预算**(tools/collect.py 的 timeout=40)⇒⇒ 预算被 top 吃光
    ⇒⇒ **后面的 swap/内存片段根本没跑到** ⇒⇒ 采集面把「读不到」折成「没有」
    ⇒⇒ infer-01 的 swap 告警因此停在**陈旧读数**上(实测连续 41 轮 partial_streak,
      reason = 「探针超时(已收 7 项指标, 未跑完)」)。
  · 而且 top 一直**违反** probes.d/_template.sh 的硬规矩:「任何可能阻塞在 I/O 上的外部命令
    必须封顶」—— top 从来没封顶过。

修法: CPU% 改用 iostat(实测 1.01s)当主源, top 只作**封顶**兜底(≤5s, 照 vol_usage.sh 的
bg+kill 范式)⇒⇒ 整段探针在 MBP 上从 40.79s 降到 2.4~4.2s。

本用例集把「不许再出现无封顶的阻塞命令」钉死。
"""
import re
import subprocess
import sys
import tempfile
import time
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import collect  # noqa: E402

PROBE = collect.PROBE
# 采集器给整段远端脚本的共享预算(tools/collect.py 的 timeout=40)。
PROBE_BUDGET_S = 40
# top 兜底允许占的上限(照 vol_usage.sh 的封顶范式; _template.sh 要求单个封顶 ≤5s)。
TOP_FALLBACK_CAP_S = 5


class ProbeCpuMeasurement(unittest.TestCase):
    def test_iostat_is_the_primary_cpu_source(self):
        """CPU% 必须优先走 iostat(自带上界, 实测 1.01s)。"""
        self.assertIn("/usr/sbin/iostat", PROBE,
                      "CPU% 必须改用 iostat —— top 在 MBP 上实测要 40.79s")

    def test_top_fallback_is_capped(self):
        """⚠ top 兜底必须封顶(否则又回到「一个命令吃光 40s 预算」的老路)。"""
        # 兜底段必须同时出现「后台起」与「kill」两个要素。
        self.assertRegex(PROBE, r"\(\s*/usr/bin/top[^)]*\)\s*&", "top 兜底必须后台起(便于 kill)")
        self.assertIn("kill -TERM", PROBE, "top 兜底必须有 kill 兜底")

    def test_top_fallback_cap_is_within_the_house_limit(self):
        """封顶秒数必须在 _template.sh 规定的 ≤5s 之内(总和要留得出 40s 预算)。"""
        caps = [int(m) for m in re.findall(r"sleep (\d+); kill -TERM", PROBE)]
        self.assertTrue(caps, "兜底段必须有一个 sleep N; kill -TERM 的看门狗")
        for cap in caps:
            self.assertLessEqual(cap, TOP_FALLBACK_CAP_S,
                                 f"封顶 {cap}s 超过 _template.sh 规定的 ≤{TOP_FALLBACK_CAP_S}s")

    def test_no_uncapped_top_in_command_substitution(self):
        """⚠ 不许再有 `$(... top ...)` 这种**拿不到就卡死**的写法。"""
        # 命令替换里出现 top ⇒⇒ 它在管道里没法被 kill ⇒⇒ 必须走封顶范式。
        offenders = re.findall(r"\$\([^)]*top[^)]*\)", PROBE)
        self.assertEqual(offenders, [], f"探针里有未封顶的 top 命令替换: {offenders}")


class ProbeRunsInsideTheBudget(unittest.TestCase):
    """回归: 整段探针在本机必须**明显快于** 40s 预算(旧版在 MBP 上是 40.79s ⇒ 刚好超)。"""

    def test_probe_finishes_well_inside_the_budget(self):
        # ⚠ 落点必须在临时目录 —— 测试不许往仓里写文件(hermetic)。
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "probe.sh"
            script.write_text(PROBE, encoding="utf-8")
            start = time.time()
            proc = subprocess.run(["sh", str(script)], capture_output=True, text=True, timeout=60)
            elapsed = time.time() - start
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertLess(elapsed, PROBE_BUDGET_S / 2,
                        f"探针耗时 {elapsed:.1f}s —— 预算只有 {PROBE_BUDGET_S}s, "
                        f"一半都不该到(旧版 top 是 40.79s ⇒⇒ 正好把预算吃光)")
        self.assertIn("cpu_pct=", proc.stdout)


class ProbeNetstatNumericOnly(unittest.TestCase):
    """netstat 不加 -n 会在 DNS 上游无响应时卡在接口 IP 反向解析里（2026-12-30 实测）。

    实测 unit-studio / studio-ts 上 `netstat -ib` >15s 卡死（停在 swap_pct 后、net_rx 前超时），
    `netstat -inb` 仅 0.15s 且列位完全一致。
    """

    def _command_lines(self) -> str:
        return "\n".join(l for l in PROBE.splitlines() if not l.strip().startswith("#"))

    def test_netstat_in_probe_has_numeric_flag(self):
        calls = re.findall(r"netstat\s+(-[a-zA-Z]+)", self._command_lines())
        self.assertTrue(calls, "PROBE 里应存在 netstat 调用")
        for flags in calls:
            self.assertIn("n", flags, f"netstat 调用必须带 -n 禁止反向 DNS 解析: netstat {flags}")

    def test_no_bare_netstat_ib_without_n(self):
        self.assertNotIn("netstat -ib ", self._command_lines())


if __name__ == "__main__":
    unittest.main()
