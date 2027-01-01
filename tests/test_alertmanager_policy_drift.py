"""Alertmanager 策略快照的脱敏安全与漂移核对测试。"""
import json
import subprocess
import sys
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
SNAP = REPO / "deploy" / "alertmanager-config" / "alertmanager.snapshot.yml"


class AlertmanagerSnapshotTests(unittest.TestCase):
    def test_committed_snapshot_has_only_redacted_urls(self):
        sys.path.insert(0, str(REPO / "tools"))
        import alertmanager_policy_drift as m
        text = SNAP.read_text(encoding="utf-8")
        self.assertEqual(m._non_secret_urls(text), [])
        self.assertNotIn("password", text.lower())
        self.assertIn("inhibit_rules", text)
        self.assertIn("route", text)

    def test_check_detects_policy_mismatch_and_bad_url(self):
        sys.path.insert(0, str(REPO / "tools"))
        import alertmanager_policy_drift as m
        orig = SNAP.read_text(encoding="utf-8")
        self.assertTrue(m.check(orig)["ok"])
        mutated = orig.replace("repeat_interval: 30m", "repeat_interval: 45m", 1)
        self.assertFalse(m.check(mutated)["ok"])
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "bad.yml"
            bad.write_text(orig.replace("url: <secret>", "url: https://example.invalid/secret-token", 1), encoding="utf-8")
            res = m.check(orig, snap_path=bad)
            self.assertFalse(res["ok"])
            self.assertEqual(res["issues"][0]["type"], "non_redacted_url_in_snapshot")

    def test_missing_snapshot_file_fails_closed(self):
        sys.path.insert(0, str(REPO / "tools"))
        import alertmanager_policy_drift as m
        res = m.check("route: {}\n", snap_path=REPO / "deploy/alertmanager-config/nonexistent.yml")
        self.assertFalse(res["ok"])


if __name__ == "__main__":
    unittest.main()
