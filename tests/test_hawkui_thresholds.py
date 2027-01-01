"""阈值 SSOT 收敛的离线合同。

要护住的语义:
  1. 阈值只有一个来源 —— config/thresholds.toml(采集器真正在用的那份);
  2. 面板不再持有第二套阈值表(config.json 里遗留的 thresholds 必须被忽略);
  3. 判定只有一个来源 —— hub 判完的 firing 告警; 面板只投影, 不自己再判一遍;
  4. 改写阈值时保留 thresholds.toml 的注释与结构(逐行定点改, 不重排文件)。
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

from hawkui import observation
from hawkui import thresholds

ROOT = Path(__file__).resolve().parent.parent
THRESHOLDS = ROOT / "config" / "thresholds.toml"
TEXT = THRESHOLDS.read_text()


class ThresholdSource(unittest.TestCase):
    def test_repo_thresholds_are_the_only_source(self):
        raw = thresholds.parse(TEXT)
        self.assertIn("disk_used_pct", raw)
        self.assertEqual(raw["disk_used_pct"]["warn"], 80)
        self.assertEqual(raw["disk_used_pct"]["crit"], 90)
        # 两档模型: 每个可编辑组都要有 warn 与 crit
        values = thresholds.group_values(raw)
        for group in thresholds.EDITABLE_GROUPS:
            with self.subTest(group=group):
                self.assertIn("warn", values[group])
                self.assertIn("crit", values[group])

    def test_flatten_produces_two_rules_per_group(self):
        rules = thresholds.flatten(thresholds.parse(TEXT))
        disk = [r for r in rules if r["metric"] == "disk_used_pct"]
        self.assertEqual({r["severity"] for r in disk}, {"warn", "crit"})
        self.assertEqual({r["op"] for r in disk}, {">="})

    def test_groups_view_separates_editable_from_collector_only(self):
        rows = {r["group"]: r for r in thresholds.groups_view(thresholds.parse(TEXT))}
        self.assertTrue(rows["disk_used_pct"]["editable"])
        self.assertFalse(rows["derp_bj_fail"]["editable"])
        self.assertFalse(rows["reach"]["editable"]) if "reach" in rows else None

    def test_apply_groups_rewrites_values_and_keeps_comments(self):
        new_text = thresholds.apply_groups(
            TEXT, [{"group": "disk_used_pct", "warn": 75, "crit": 88}])
        self.assertIn("warn = 75", new_text)
        self.assertIn("crit = 88", new_text)
        # 注释与未改动的组必须原样保留
        self.assertIn("# 告警阈值集中地", new_text)
        self.assertIn("[mem_used_pct]", new_text)
        self.assertIn("warn = 90", new_text)
        self.assertEqual(len(new_text.splitlines()), len(TEXT.splitlines()))

    def test_apply_groups_preserves_float_shape(self):
        new_text = thresholds.apply_groups(
            TEXT, [{"group": "load_per_core", "warn": 3, "crit": 5}])
        self.assertIn("warn = 3.0", new_text)
        self.assertIn("crit = 5", new_text)

    def test_apply_groups_ignores_unknown_group(self):
        new_text = thresholds.apply_groups(TEXT, [{"group": "not_a_group", "warn": 1}])
        self.assertEqual(new_text, TEXT)

    def test_validate_groups_rejects_junk(self):
        with self.assertRaises(ValueError):
            thresholds.validate_groups([{"group": "disk_used_pct", "warn": "80"}])
        with self.assertRaises(ValueError):
            thresholds.validate_groups([{"group": "reach", "warn": 1}])
        with self.assertRaises(ValueError):
            thresholds.validate_groups([{"group": "disk_used_pct", "warn": True}])
        with self.assertRaises(ValueError):
            thresholds.validate_groups([])
        clean = thresholds.validate_groups(
            [{"group": "disk_used_pct", "warn": 80, "crit": 90}])
        self.assertEqual(clean[0]["group"], "disk_used_pct")


class ThresholdProjection(unittest.TestCase):
    def setUp(self):
        self.rules = thresholds.flatten(thresholds.parse(TEXT))

    def test_projects_metric_firing_alerts_only(self):
        alerts = {
            "infer-01/disk": {"host": "infer-01", "check": "disk", "severity": "warn",
                              "status": "firing", "count": 104, "msg": "disk_used_pct=87.0% (>= 80)",
                              "last_ts": 100.0},
            "embp2014/reach": {"host": "embp2014", "check": "reach", "severity": "info",
                               "status": "firing", "count": 21, "msg": "不可达"},
            "infra-ops-01/svc:x": {"host": "infra-ops-01", "check": "svc:infra-ops-01-coredns:tcp",
                                   "severity": "warn", "status": "firing", "count": 1, "msg": "服务检查 QUERY_FAILED"},
            "old/one": {"host": "old", "check": "disk", "severity": "warn",
                        "status": "resolved", "count": 3, "msg": "已恢复"},
        }
        hosts = {"infer-01": {"disk_used_pct": 87.0}}
        rows = thresholds.project_firing(alerts, self.rules, hosts)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["host"], "infer-01")
        self.assertEqual(row["metric"], "disk_used_pct")
        self.assertEqual(row["value"], 87.0)
        self.assertEqual(row["threshold"], 80)     # warn 档
        self.assertEqual(row["severity"], "warn")

    def test_crit_alert_uses_crit_threshold(self):
        alerts = {"x/disk": {"host": "x", "check": "disk", "severity": "crit",
                             "status": "firing", "count": 1, "msg": "爆"}}
        rows = thresholds.project_firing(alerts, self.rules, {})
        self.assertEqual(rows[0]["threshold"], 90)

    def test_projection_shape_matches_legacy_custom_alerts(self):
        """前端与 swiftbar 依赖的字段一个都不能少。"""
        alerts = {"x/swap": {"host": "x", "check": "swap", "severity": "warn",
                             "status": "firing", "count": 2, "msg": "m"}}
        row = thresholds.project_firing(alerts, self.rules, {})[0]
        for key in ("host", "metric", "op", "value", "threshold", "severity"):
            self.assertIn(key, row)

    def test_projection_op_matches_flatten_op(self):
        """投影行的 op 必须与 flatten() 同口径。

        面板把这行渲染成 "CPU 已用 % >= 90" —— 显示的比较符必须就是真判据;
        若这里写死成 ">"(2026-12-05 修复前的状态), 面板显示与实际触发口径打架。
        """
        ops = {r["op"] for r in self.rules}
        self.assertEqual(len(ops), 1, "flatten() 的 op 必须唯一")
        op = ops.pop()
        alerts = {"x/disk": {"host": "x", "check": "disk", "severity": "warn",
                             "status": "firing", "count": 1, "msg": "m"}}
        rows = thresholds.project_firing(alerts, self.rules, {})
        self.assertEqual([r["op"] for r in rows], [op])


class ThresholdOpSemantics(unittest.TestCase):
    """op 语义必须处处同一口径: flatten() / project_firing() / 前端 / observation.py。

    2026-12-05 修复轮: observation.py 只分叉 '>' 与 '<' ⇒ '>=' 落到 else False,
    一条告警都不报(当时是死代码, 但口径也得对)。
    """

    def _alerts(self, op, limit, value, history=(), for_minutes=0):
        hosts = {"h": {"state": "up", "observation_result": "success",
                       "observed_at": 1000.0, "disk_used_pct": value}}
        rules = [{"metric": "disk_used_pct", "op": op, "value": limit,
                  "severity": "warn", "for_minutes": for_minutes}]
        return observation.threshold_alerts(hosts, list(history), rules, now=1000.0)

    def test_every_comparison_op_is_supported(self):
        """四种算子都要正确判越线(阈值点本身也算越线)。"""
        cases = (
            # (op, limit, value, 是否应告警)
            (">", 90, 89, False),
            (">", 90, 90, False),      # 严格大于: 恰等于阈值不算
            (">", 90, 91, True),
            (">=", 90, 89, False),
            (">=", 90, 90, True),      # 大于等于: 恰等于阈值即越线(采集器口径)
            (">=", 90, 91, True),
            ("<", 90, 91, False),
            ("<", 90, 90, False),
            ("<", 90, 89, True),
            ("<=", 90, 91, False),
            ("<=", 90, 90, True),
            ("<=", 90, 89, True),
        )
        for op, limit, value, expected in cases:
            with self.subTest(op=op, limit=limit, value=value):
                alerts = self._alerts(op, limit, value)
                self.assertEqual(bool(alerts), expected)

    def test_unknown_op_does_not_guess(self):
        """未知算子不猜口径(不报, 也不炸)。"""
        self.assertEqual(self._alerts("!=", 90, 999), [])

    def test_non_numeric_reading_is_never_a_breach(self):
        """None / 布尔 / 文本读数都不是越线(缺样本不等于故障)。"""
        for value in (None, True, "90"):
            with self.subTest(value=value):
                self.assertFalse(observation.compare(value, ">=", 90))

    def test_history_row_with_none_value_does_not_raise(self):
        """历史行里的 None 不得把比较炸成 TypeError。"""
        history = (
            {"ts": 1000.0, "h": {"disk_used_pct": None}},
            {"ts": 1000.0, "h": {"disk_used_pct": 95}},
            {"ts": 1000.0, "h": {"disk_used_pct": 96}},
        )
        alerts = self._alerts(">=", 90, 97, history=history, for_minutes=5)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["op"], ">=")


if __name__ == "__main__":
    unittest.main()
