"""drift_check 的检查项**不许消失**的 CI 契约(2026-12-10, 台账 §0.43)。

背景(实测, 非推断):
  · 2026-12-10 实查并发会话的本地 `main`: 它的 `tools/drift_check.py` 相对
    `origin/main` **删掉了 520 行**(74 → 16 个函数)⇒ ⇒ 与它的 collect.py 重写
    (2154 → 496 行)同一种形状 ⇒ ⇒ **把已落地的检查项整批删掉**。
  · 受影响的至少四项: swap-residue(§0.35)、obs-jobs(§0.37)、
    observer-refusal(§0.41)、cron-entries(§0.43)。
  · ⚠ 「PR 先合」**只**在对方 **rebase** 的前提下成立: 若对方把他们的分支**合并**
    到 main 之上, git 的冲突解法可能取他们那一侧的 drift_check.py ⇒ ⇒ 这些检查项
    会被**静默抹掉** ⇒ ⇒ 而「没检查项」= 「没人喊」⇒ ⇒ 又回到 §0.37 的形状。

⇒ ⇒ 这条契约的作用: 把「别删掉」从**靠记忆**变成**靠 CI** ⇒ ⇒ 对方 rebase 之后
  这条用例会跟着进他们的分支 ⇒ ⇒ 他们一旦删掉检查项 ⇒ ⇒ **CI 直接红** ⇒ ⇒
  合并顺序不再需要人工盯着。

同族契约: tests/test_collect_check_coverage.py(采集器的 6 类检查项)。
"""
import ast
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
DRIFT_CHECK = REPO / "tools" / "drift_check.py"

# 检查项 → 必须存在的函数名(缺一个 = 那条检查项没了)
REQUIRED_CHECKS = {
    "swap-residue": "swap_residue_findings",
    "obs-jobs": "obs_jobs_findings",
    "observer-refusal": "observer_refusal_findings",
    "cron-entries": "cron_entries_findings",
    # 第三层: 站网关不可达(§0.50)⇒ ⇒ 判据裁定凭据放行的告警面
    "station-gateway": "station_gateway_findings",
    # §0.52: 连**数据源**(观测器)也要归入机器管辖 ⇒ ⇒ 它停了也得有人喊
    "station-gateway-observer": "station_gateway_observer_findings",
    # §0.54: 中枢 crontab 的声明化 ⇒ ⇒ 双向对账(声明了却没了 / 在跑却没主人)
    "hub-crontab": "hub_crontab_findings",
    "repo-sync": "repo_sync_findings",
}

# run() 里实际调用的名字(有些检查项在 run() 里走的是内部助手)
WIRED_NAMES = {
    "swap-residue": {"swap_residue_findings", "_swap_residue_assess"},
    "obs-jobs": {"obs_jobs_findings", "obs_jobs_findings_from_disk"},
    "observer-refusal": {"observer_refusal_findings", "observer_refusal_findings_from_disk"},
    "cron-entries": {"cron_entries_findings", "cron_entries_findings_from_disk"},
    "hub-crontab": {"hub_crontab_findings", "hub_crontab_findings_from_disk"},
    "repo-sync": {"repo_sync_findings", "repo_sync_findings_from_disk"},
    "station-gateway": {"station_gateway_findings", "station_gateway_from_disk"},
}

# ⚠ 必须在**本文件某处**被调用的名字(不要求 run() 直接调)⇒ ⇒
#   观测器检查是由 station_gateway_from_disk 调的 ⇒ ⇒ 不在 WIRED_NAMES 里,
#   但「函数存在」不等于「有人用它」⇒ ⇒ 这档单独盯。
CALLED_ANYWHERE = {
    "station-gateway-observer": {"station_gateway_observer_findings"},
}


def top_level_functions(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {node.name for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}


def drift_check_source() -> str:
    return DRIFT_CHECK.read_text(encoding="utf-8")


class ChecksMustExist(unittest.TestCase):
    def test_functions_present(self):
        present = top_level_functions(DRIFT_CHECK)
        for kind, func in REQUIRED_CHECKS.items():
            self.assertIn(func, present, f"drift_check 少了 {kind} 检查项({func}) ⇒ ⇒ "
                                         f"这条检查项被删掉了 ⇒ ⇒ 台账对应的洞会重新静默")

    def test_checks_are_wired_into_run(self):
        """函数在但没被 run() 调用 ⇒ ⇒ 等于没有 ⇒ ⇒ 必须同时验「接进去了」。"""
        source = drift_check_source()
        tree = ast.parse(source)
        run_fn = next(n for n in tree.body
                      if isinstance(n, ast.FunctionDef) and n.name == "run")
        called = {n.func.id for n in ast.walk(run_fn)
                  if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        for kind, names in WIRED_NAMES.items():
            self.assertTrue(names & called,
                            f"{kind} 检查项没被 run() 调用 ⇒ ⇒ 等于没做(找了 {names})")

    def test_helpers_are_called_somewhere(self):
        """⚠ 「函数存在」不等于「有人用它」⇒ ⇒ 这档盯「本文件某处被调用」。

        (观测器检查由 station_gateway_from_disk 调用 ⇒ ⇒ 不在 run() 里直接调。)
        """
        tree = ast.parse(drift_check_source())
        called = {n.func.id for n in ast.walk(tree)
                  if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        for kind, names in CALLED_ANYWHERE.items():
            self.assertTrue(names & called,
                            f"{kind} 检查项的函数没被任何地方调用 ⇒ ⇒ 等于没做(找了 {names})")

    def test_no_drift_check_shrink(self):
        """⚠ 粗粒度护栏: drift_check 曾被重写式删掉 520 行 ⇒ ⇒ 盯住规模。"""
        lines = len(drift_check_source().splitlines())
        self.assertGreater(lines, 600,
                           f"drift_check 只剩 {lines} 行 ⇒ ⇒ 疑似被重写式删减 ⇒ ⇒ "
                           f"请逐项确认检查项还在(REQUIRED_CHECKS 只覆盖了四类)")


if __name__ == "__main__":
    unittest.main()
