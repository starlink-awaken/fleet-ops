"""drift_check 的 collect-launch 检查项(2026-12-09):中枢 collect 步不得经 uv 包装。

背景: 2026-12-09 中枢 16 台 lab 机整体假 down, 根因闭合为 —— launchd 拉起的
`uv run --script` 进程访问实验室网段(192.168.77.0/24)会被系统拒绝(connect() ⇒
errno=65 EHOSTUNREACH)⇒ ⇒ 那一轮采集把 16 台机器全判 down ⇒ ⇒ 告警面被投影成
16 条 reach 假告警(34 firing 里 20 条 reach)。

同一台机、同一秒、**同一个解释器二进制**、同一批目标: 直接执行 ⇒ ⇒ 全部可达;
经 uv 包装 ⇒ ⇒ 全部 65 ⇒ ⇒ 变量是**启动路径**, 不是解释器身份、不是并发、
不是目标机故障。

⇒ ⇒ 中枢的 collect 步必须用绝对路径的解释器直接跑。这条不变量此前只写在 cycle.sh
的一行注释里 ⇒ ⇒ 并发改动顺手拍平时没有任何工具会发现 ⇒ ⇒ 现在它是机器可判的契约:
drift_check 在中枢上每小时查一次, 拍平即 crit 告警。
"""
import sys
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import drift_check  # noqa: E402


OK_CYCLE = """#!/bin/sh
echo "$(stamp) == collect"
if [ "$ME" = unit-mac-03 ] && [ "$HUB" = unit-mac-03 ]; then
  # 直跑解释器
  step collect /opt/homebrew/bin/python3.13 -B tools/collect.py --notify || echo "$(stamp) collect rc=$?"
else
  step collect uv run --script tools/collect.py --notify || echo "$(stamp) collect rc=$?"
fi
echo done
"""

BROKEN_UV = """#!/bin/sh
echo "$(stamp) == collect"
if [ "$ME" = unit-mac-03 ] && [ "$HUB" = unit-mac-03 ]; then
  step collect uv run --script tools/collect.py --notify || echo "$(stamp) collect rc=$?"
else
  step collect uv run --script tools/collect.py --notify || echo "$(stamp) collect rc=$?"
fi
"""

FLATTENED = """#!/bin/sh
echo "$(stamp) == collect"
step collect uv run --script tools/collect.py --notify || echo "$(stamp) collect rc=$?"
"""

NO_ABS_PATH = """#!/bin/sh
echo "$(stamp) == collect"
if [ "$ME" = unit-mac-03 ] && [ "$HUB" = unit-mac-03 ]; then
  step collect python3 -B tools/collect.py --notify || echo "$(stamp) collect rc=$?"
fi
"""


class CollectLaunch(unittest.TestCase):
    def test_ok_shape_has_no_finding(self):
        self.assertEqual(drift_check.collect_launch_findings(OK_CYCLE), [])

    def test_uv_wrapper_is_crit(self):
        f = drift_check.collect_launch_findings(BROKEN_UV)
        self.assertEqual(len(f), 1, f)
        self.assertEqual(f[0]["kind"], "collect-launch")
        self.assertEqual(f[0]["severity"], "crit")
        self.assertIn("errno=65", f[0]["msg"])

    def test_else_branch_is_not_judged(self):
        """else 分支(非中枢节点)用 uv 路径是允许的 ⇒ ⇒ 不能误报。"""
        f = drift_check.collect_launch_findings(OK_CYCLE)
        self.assertEqual(f, [])

    def test_flattened_shape_is_crit(self):
        """整个特例分支被拍平(并发改动最可能的形态)⇒ ⇒ 必须报出来。"""
        f = drift_check.collect_launch_findings(FLATTENED)
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["severity"], "crit")

    def test_relative_interpreter_is_crit(self):
        f = drift_check.collect_launch_findings(NO_ABS_PATH)
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["severity"], "crit")

    def test_unreadable_is_crit_not_silent(self):
        """读不到 ≠ 没有 ⇒ ⇒ 报 crit, 不报一致。"""
        with tempfile.TemporaryDirectory() as d:
            fake = Path(d) / "cycle.sh"
            with mock.patch.object(drift_check, "CYCLE_SCRIPT", fake):
                f = drift_check.collect_launch_findings_from_disk()
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["severity"], "crit")
        self.assertIn("读不到", f[0]["msg"])

    def test_repo_state_is_consistent(self):
        """仓内实况自检: 本仓当前的 cycle.sh 必须满足契约(否则 CI 会红)。"""
        text = (Path(__file__).resolve().parent.parent / "tools" / "cycle.sh").read_text()
        self.assertEqual(drift_check.collect_launch_findings(text), [],
                         "仓内 cycle.sh 的中枢 collect 步违反了 collect-launch 契约")


if __name__ == "__main__":
    unittest.main()
