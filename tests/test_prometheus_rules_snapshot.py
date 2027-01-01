"""deploy/prometheus-rules 快照的格式、唯一性与漂移核对工具测试。"""
import json
import subprocess
import sys
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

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



class PrometheusMainConfigSnapshotTests(unittest.TestCase):
    def test_prometheus_yml_snapshot_structure_and_no_literal_secrets(self):
        p = REPO / "deploy/prometheus-config/prometheus.yml"
        self.assertTrue(p.is_file())
        doc = yaml.safe_load(p.read_text(encoding="utf-8"))
        self.assertIn("scrape_configs", doc)
        self.assertIn("rule_files", doc)
        self.assertIsInstance(doc["scrape_configs"], list) and len(doc["scrape_configs"]) >= 5

        def walk(o):
            if isinstance(o, dict):
                for k, v in o.items():
                    if k in ("password", "bearer_token", "credentials"):
                        self.fail(f"快照不得含明文敏感字段 {k}")
                    walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)
        walk(doc)

    def test_check_config_detects_drift_and_cli_flag(self):
        sys.path.insert(0, str(REPO / "tools"))
        import prometheus_rules_drift as d
        with tempfile.TemporaryDirectory() as td:
            fake_live = Path(td) / "prometheus.yml"
            import shutil
            shutil.copy2(REPO / "deploy/prometheus-config/prometheus.yml", fake_live)
            self.assertTrue(d.check_config(fake_live)["ok"])
            fake_live.write_text("scrape_configs: []\n")
            self.assertFalse(d.check_config(fake_live)["ok"])
            self.assertEqual(d.check_config(Path(td) / "missing.yml")["issues"][0]["type"], "missing_live_config")
        r = subprocess.run([
            sys.executable, str(REPO / "tools/prometheus_rules_drift.py"), "--include-config",
            "--rules-dir", str(SNAP),
            "--config-file", str(REPO / "deploy/prometheus-config/prometheus.yml"),
        ],
                           check=False, capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stdout)
        body = json.loads(r.stdout)
        self.assertTrue(body["ok"] and body["config"]["ok"])
