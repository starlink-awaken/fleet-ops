"""阈值 SSOT 收敛的离线合同。

要护住的语义:
  1. 阈值只有一个来源 —— config/thresholds.toml(采集器真正在用的那份);
  2. 面板不再持有第二套阈值表(config.json 里遗留的 thresholds 必须被忽略);
  3. 判定只有一个来源 —— hub 判完的 firing 告警; 面板只投影, 不自己再判一遍;
  4. 改写阈值时保留 thresholds.toml 的注释与结构(逐行定点改, 不重排文件)。
"""
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
