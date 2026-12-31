"""采集器 ↔ 面板 的阈值算子口径交叉断言(DoD G7)。

为什么要有这条: 阈值算子(>= 还是 >)在仓内曾有**四处**独立实现
(hawkui/thresholds.py 的 OP、hawkui/domains.py 的默认值、hawkui/observation.py 的
compare()、tools/collect.py 的 breaches())。2026-12-05 最终评审 I-2 实证过:
把 tools/collect.py 里的 `>=` 改回 `>` 之后, **全套测试仍然全绿** —— 口径分歧可以
静默复活而无人察觉("面板判 ok / 采集器判 crit")。

⇒ 这条测试把 G7 从"注释里的承诺"升级为"被测试锁住的约定":
对**同一份 config/thresholds.toml**、同一组**边界值**(恰好等于 warn / 恰好等于 crit /
两者之间 / 高于 crit / 低于 warn),断言采集器 collect.breaches() 给出的严重度与
面板 hawkui.thresholds.flatten() + hawkui.domains._metric_status() 给出的严重度**相同**。

⚠ 这条测试必须在"把采集器算子改回 `>`"时变红 —— 边界值正是为此选的:
   恰好等于 warn 时, ">=" 判 warn, ">" 判 ok。
"""
import pathlib
import sys
import tomllib
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent

sys.path.insert(0, str(ROOT / "tools"))
sys.path.append(str(ROOT))          # collect.py 要 import hawkui.*
import collect  # noqa: E402

from hawkui import domains, thresholds  # noqa: E402

THRESHOLDS = ROOT / "config" / "thresholds.toml"

# 采集器 breaches() 里用 warn/crit 两档判定的那几组(check 名 → 指标名)。
# ⚠ 只列"采集器真的判"的组: sshkey_perm_bad / ts_gui_only 是开关型判定
#   (非 0 即 crit),与 warn/crit 两档语义不同, 不在 G7 的口径范围内。
COLLECTOR_CHECKS = (
    ("disk", "disk_used_pct"),
    ("mem", "mem_used_pct"),
    ("load", "load_per_core"),
    ("cpu", "cpu_used_pct"),
    ("temp", "temp_c"),
    ("swap", "swap_used_pct"),
    ("sshbrute", "sshbrute_10m"),
    ("panic", "panic_count_24h"),
    ("tb_ip_acio", "tb_ip_acio_fw_2m"),
)


def boundary_values(warn, crit) -> dict:
    """一组边界值: 低于 warn / 恰好 warn / 两者之间 / 恰好 crit / 高于 crit。"""
    return {
        "below_warn": max(0.0, warn - 1),
        "exactly_warn": warn,
        "between": (warn + crit) / 2,
        "exactly_crit": crit,
        "above_crit": crit + 1,
    }


def collector_severity(out: dict, check: str) -> str:
    """采集器判定结果 → 严重度名(None = 正常 ⇒ ok)。"""
    verdict = out.get(check)
    return "ok" if verdict is None else verdict[0]


class ThresholdOperatorParityTests(unittest.TestCase):
    """同一数值, 采集器与面板必须给出同一个严重度。"""

    @classmethod
    def setUpClass(cls):
        cls.raw = tomllib.loads(THRESHOLDS.read_text())
        cls.rules = thresholds.flatten(cls.raw)

    def _panel_status(self, metric, value):
        metric_rules = [r for r in self.rules if r["metric"] == metric]
        status, _hit = domains._metric_status(value, metric_rules)
        return status

    def test_collector_and_panel_agree_on_boundary_values(self):
        for check, metric in COLLECTOR_CHECKS:
            group = self.raw.get(metric)
            self.assertIsNotNone(group, f"thresholds.toml 里没有 {metric} 组")
            warn, crit = group["warn"], group["crit"]
            for label, value in boundary_values(warn, crit).items():
                with self.subTest(metric=metric, boundary=label, value=value):
                    out = collect.breaches({metric: value}, self.raw, "worker", "parity-host")
                    self.assertIn(check, out,
                                  f"采集器没有判定 {metric}(这一组必须参与告警判定)")
                    got = collector_severity(out, check)
                    want = self._panel_status(metric, value)
                    self.assertEqual(
                        got, want,
                        f"{metric}={value}: 采集器判 {got!r}、面板判 {want!r} —— "
                        f"口径不一致(算子必须只有一处出处)")

    def test_operator_constant_is_the_agreed_one(self):
        """口径本身: 值恰等于阈值 ⇒ 越线。"""
        self.assertEqual(thresholds.OP, ">=")

    def test_collector_takes_operator_from_thresholds_module(self):
        """采集器不许自己写死算子 —— 必须取 hawkui.thresholds.OP。"""
        self.assertTrue(hasattr(collect, "THRESHOLD_OP"),
                        "collect.py 没有暴露 THRESHOLD_OP —— 算子可能又被写死了一份")
        self.assertIs(collect.THRESHOLD_OP, thresholds.OP)

    def test_domains_default_operator_comes_from_thresholds_module(self):
        """面板归一层的默认算子也必须取同一个常量(不再写死字面量)。"""
        src = (ROOT / "hawkui" / "domains.py").read_text()
        self.assertNotIn('rule.get("op", ">=")', src,
                         "hawkui/domains.py 又把默认算子写死了一份")

    def test_flatten_emits_one_single_operator(self):
        """面板规则行里的 op 必须唯一 —— 否则同一指标会有两套判定。"""
        ops = {r["op"] for r in self.rules}
        self.assertEqual(len(ops), 1, f"flatten() 产出了多个 op: {ops}")
        self.assertEqual(ops.pop(), thresholds.OP)


if __name__ == "__main__":
    unittest.main()
