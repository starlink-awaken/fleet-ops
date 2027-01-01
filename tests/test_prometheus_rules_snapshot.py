"""deploy/prometheus-rules 快照的格式、唯一性与漂移核对工具测试。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
SNAP = REPO / "deploy" / "prometheus-rules"


class PrometheusRulesSnapshotTests(unittest.TestCase):
    def test_snapshots_valid_yaml_and_unique_rule_names(self):
        files = sorted(SNAP.glob("*.yml")) + sorted(SNAP.glob("*.yaml"))
        files = sorted(set(files))
        self.assertEqual(len(files), 4)
        names = []
        for f in files:
            doc = yaml.safe_load(f.read_text(encoding="utf-8"))
            self.assertIsInstance(doc, dict, f.name)
            groups = doc.get("groups")
            self.assertIsInstance(groups, list) and groups
            for g in groups:
                self.assertIn("name", g)
                self.assertIsInstance(g.get("rules"), list) and g["rules"]
                for r in g["rules"]:
                    self.assertIn("expr", r)
                    has_alert = "alert" in r
                    has_record = "record" in r
                    self.assertTrue(has_alert ^ has_record, f"{f.name} 每条规则须恰含 alert 或 record 之一")
                    names.append(r.get("alert") or r.get("record"))
        self.assertEqual(len(names), len(set(names)), "规则名在快照内必须全局唯一")

    def test_drift_tool_matches_real_live_dir_when_unchanged(self):
        live = Path.home() / "monitoring/prometheus-fleet/rules"
        if not live.is_dir():
            self.skipTest("非 MBP 本机无线上目录，跳过实机核对")
        r = subprocess.run([sys.executable, str(REPO / "tools/prometheus_rules_drift.py"), "--rules-dir", str(live)],
                           check=False, capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertTrue(json.loads(r.stdout)["ok"])

    def test_drift_tool_flags_missing_mismatch_and_untracked(self):
        sys.path.insert(0, str(REPO / "tools"))
        import prometheus_rules_drift as d
        import shutil
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            for f in SNAP.glob("*.rules.yml"):
                shutil.copy2(f, td_p / f.name)
            self.assertTrue(d.check(td_p)["ok"])
            # hash mismatch
            (td_p / "fleet-node-exporter.rules.yml").write_text("groups: []\n")
            res = d.check(td_p)
            self.assertFalse(res["ok"])
            self.assertTrue(any(i["type"] == "hash_mismatch" for i in res["issues"]))
            shutil.copy2(SNAP / "fleet-node-exporter.rules.yml", td_p / "fleet-node-exporter.rules.yml")
            # untracked extra file
            (td_p / "rogue.rules.yml").write_text("groups: []\n")
            res2 = d.check(td_p)
            self.assertFalse(res2["ok"])
            self.assertTrue(any(i["type"] == "untracked_live" for i in res2["issues"]))
            (td_p / "rogue.rules.yml").unlink()
            # missing live file
            (td_p / "capacity-prediction.rules.yml").unlink()
            res3 = d.check(td_p)
            self.assertFalse(res3["ok"])
            self.assertTrue(any(i["type"] == "missing_live" for i in res3["issues"]))


if __name__ == "__main__":
    unittest.main()



class EmptySnapshotGuardTests(unittest.TestCase):
    def test_empty_snapshot_dir_does_not_report_untracked_flood(self):
        sys.path.insert(0, str(REPO / "tools"))
        import prometheus_rules_drift as d
        with tempfile.TemporaryDirectory() as td:
            orig = d.SNAP_DIR
            d.SNAP_DIR = Path(td) / "no-snap-dir"
            try:
                res = d.check(Path(td))
            finally:
                d.SNAP_DIR = orig
            self.assertFalse(res["ok"])
            self.assertTrue(any(i["type"] == "empty_snapshot" for i in res["issues"]))
            self.assertFalse(any(i["type"] == "untracked_live" for i in res["issues"]))

    def test_task_audit_script_contains_rules_drift_block(self):
        text = (REPO / "tools/fleet-task-audit.sh").read_text(encoding="utf-8")
        self.assertIn("prometheus_rules_drift.py", text)
        r = subprocess.run(["bash", "-n", str(REPO / "tools/fleet-task-audit.sh")],
                           check=False, capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stderr)
