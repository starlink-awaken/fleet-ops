"""仓内自检:中枢(unit-mac-03)的周期采集**不得经 uv 包装启动**。

背景(2026-12-09 闭环, 完整证据见 docs/PLAN-2026-12-05-unit-site-reliability.md §0.32):
launchd 周期里用 `uv run --script tools/collect.py` 拉起采集器时, 采集器连实验室网段
(192.168.77.0/24)的目标机**一律 connect() 失败(EHOSTUNREACH=65)**, 16 台 lab 机器被
整体判 down ⇒ ⇒ 告警面被这同一次路径失败投影成 16 条 reach 告警(34 firing 里 20 条 reach)。

同一台机、同一秒、**同一个解释器二进制**、同一批目标, 直接执行 ⇒ ⇒ 全部可达;
经 uv 包装 ⇒ ⇒ 全部 65 ⇒ ⇒ 变量是**启动路径**, 不是解释器身份、不是并发、不是目标机故障。
⇒ ⇒ 中枢的 collect 步必须走「可直接执行的解释器」(绝对路径), 不能走 uv 包装。

为什么要有这个用例: 这条不变量此前**只写在 cycle.sh 的一行注释里** ⇒ ⇒ 注释被并发
改动顺手删掉时, 没有任何工具会发现, 周期继续跑、告警继续刷 ⇒ ⇒ 把它变成机器可判的契约。
(中枢上还有 drift_check 的 collect-launch 检查项做运行期兜底, 本用例是仓内/CI 侧的第一道。)
"""
import sys
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import drift_check  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
CYCLE = REPO / "tools" / "cycle.sh"


class HubCollectLauncher(unittest.TestCase):
    def setUp(self):
        self.text = CYCLE.read_text()

    def test_cycle_sh_readable(self):
        # 前置: 文件存在且可读(读不到 ≠ 没有 ⇒ 直接失败, 不静默跳过)
        self.assertIn("step collect", self.text)

    def test_repo_cycle_sh_satisfies_contract(self):
        """仓内实况自检: 本仓当前的 cycle.sh 必须满足 collect-launch 契约(否则 CI 会红)。"""
        f = drift_check.collect_launch_findings(self.text)
        self.assertEqual(f, [], f"仓内 cycle.sh 违反 collect-launch 契约: {f}")

    def test_hub_branch_is_direct_interpreter(self):
        """中枢特例分支必须存在, 且其 collect 步是绝对路径解释器。"""
        bodies = drift_check._hub_branch_bodies(self.text, drift_check.LAB_LAN_HUB)
        self.assertTrue(bodies, "cycle.sh 里找不到中枢特例分支")
        steps = [s.strip() for b in bodies for s in b
                 if s.strip().startswith("step collect ") and drift_check.COLLECT_SCRIPT in s]
        self.assertTrue(steps, "中枢特例分支里没有 collect 步")
        for step in steps:
            self.assertNotIn("uv run", step,
                             f"中枢 collect 步经 uv 包装 ⇒ ⇒ launchd 下局域网访问被拒(errno=65): {step}")
            self.assertRegex(step, r"(^|\s)/\S*python",
                             f"中枢 collect 步未使用绝对路径的解释器: {step}")

    def test_tailscale_audit_preserves_nonzero_exit_code(self):
        """T0 审计失败时日志必须保留原始 rc，不能被 stamp 命令替换成 0。"""
        self.assertIn("step tailscale_t0_audit /bin/bash tools/audit-tailscaled-health.sh --fleet", self.text)
        self.assertIn("_ts_audit_rc=$?", self.text)
        self.assertIn("rc=${_ts_audit_rc}", self.text)


if __name__ == "__main__":
    unittest.main()
