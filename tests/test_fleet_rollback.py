"""No real hosts: exercise local rollback in a disposable HOME only."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import fleet_rollback as rollback


class FleetRollbackTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve()
        self.state = self.home / ".local/state/fleet-ops"
        self.state.mkdir(parents=True)
        self.ledger = self.state / "change-log.jsonl"
        self.snapshots = self.state / "change-snapshots"
        self.snapshots.mkdir()
        self.target = self.home / "monitoring/prometheus-fleet/rules"
        self.target.mkdir(parents=True)
        self.component = "prometheus-rules"
        self.verifier = self.home / "Project/fleet-ops/tools/fleet-backup-verify.sh"
        self.verifier.parent.mkdir(parents=True)
        self.set_verifier(0)
        (self.target / "old.yaml").write_text("original")
        (self.target / "hidden.unknown").write_text("all files count")
        (self.target / "empty-dir").mkdir()
        self.expected = rollback.digest(self.target)
        self.record = rollback.snapshot(self.ledger, self.snapshots, self.component, self.target)
        (self.target / "old.yaml").write_text("changed")
        (self.target / "new.yaml").write_text("must not survive")
        self.current = rollback.digest(self.target)

    def set_verifier(self, code):
        self.verifier.write_text(f"#!/bin/sh\nexit {code}\n")
        self.verifier.chmod(0o700)

    def run_helper(self, **kwargs):
        return rollback.rollback(
            self.ledger, self.snapshots, self.component, self.target,
            kwargs.get("id", self.record["id"]), self.verifier,
        )

    def shell(self, *args):
        return subprocess.run(
            ["bash", str(TOOLS / "fleet-change-log.sh"), *args],
            env={**os.environ, "HOME": str(self.home)},
            capture_output=True, text=True, timeout=15,
        )

    def rows(self):
        return [json.loads(line) for line in self.ledger.read_text().splitlines()]

    def assert_unchanged(self):
        self.assertEqual(rollback.digest(self.target), self.current)
        self.assertTrue(all(row["action"] != "rollback" for row in self.rows()))

    def test_verifier_failure_refuses_restore(self):
        self.set_verifier(1)
        result = self.shell("rollback", self.record["id"])
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("✅", result.stdout)
        self.assert_unchanged()

    def test_verifier_missing_refuses_restore(self):
        self.verifier.unlink()
        result = self.shell("rollback", self.record["id"])
        self.assertNotEqual(result.returncode, 0)
        self.assert_unchanged()

    def test_wrong_component_or_target_refuses(self):
        for key, value in (("component", "registry"), ("path", str(self.home / "other"))):
            with self.subTest(key=key):
                self.ledger.write_text(json.dumps({**self.record, key: value}) + "\n")
                result = self.shell("rollback", self.record["id"])
                self.assertNotEqual(result.returncode, 0)
                self.assert_unchanged()

    def test_wrong_snapshot_directory_refuses(self):
        dest = self.snapshots / "other-component" / "snapshot"
        dest.mkdir(parents=True)
        self.ledger.write_text(json.dumps({**self.record, "detail": str(dest)}) + "\n")
        self.assertNotEqual(self.shell("rollback", self.record["id"]).returncode, 0)
        self.assert_unchanged()

    def test_tampered_snapshot_refuses(self):
        (Path(self.record["detail"]) / self.target.name / "hidden.unknown").write_text("tampered")
        self.assertNotEqual(self.shell("rollback", self.record["id"]).returncode, 0)
        self.assert_unchanged()

    def test_legacy_or_non_snapshot_record_refuses(self):
        for override in ({"snapshot_schema": 1}, {"action": "change"}):
            with self.subTest(override=override):
                self.ledger.write_text(json.dumps({**self.record, **override}) + "\n")
                self.assertNotEqual(self.shell("rollback", self.record["id"]).returncode, 0)
                self.assert_unchanged()

    def test_duplicate_id_refuses(self):
        with self.ledger.open("a") as fh:
            fh.write(json.dumps(self.record) + "\n")
        self.assertNotEqual(self.shell("rollback", self.record["id"]).returncode, 0)
        self.assert_unchanged()

    def test_unsupported_remote_refuses_without_network(self):
        row = {**self.record, "component": "loki"}
        self.ledger.write_text(json.dumps(row) + "\n")
        result = self.shell("rollback", self.record["id"])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("远端组件", result.stderr)
        self.assert_unchanged()

    def test_copy_failure_does_not_touch_live_target(self):
        with patch.object(rollback, "copy_tree", side_effect=OSError("simulated copy failure")):
            with self.assertRaises(OSError):
                self.run_helper()
        self.assert_unchanged()

    def test_install_failure_restores_original(self):
        replace = os.replace

        def fail_install(source, dest):
            if Path(source).name == "staged":
                raise OSError("injected install failure")
            replace(source, dest)

        with patch.object(rollback.os, "replace", side_effect=fail_install):
            with self.assertRaises(OSError):
                self.run_helper()
        self.assert_unchanged()

    def test_readback_failure_restores_original(self):
        real_digest = rollback.digest

        def wrong_readback(path):
            if path == self.target and (self.target / "old.yaml").read_text() == "original":
                return "unexpected"
            return real_digest(path)

        with patch.object(rollback, "digest", side_effect=wrong_readback):
            with self.assertRaises(ValueError):
                self.run_helper()
        self.assert_unchanged()

    def test_symlink_inside_snapshot_refuses(self):
        source = Path(self.record["detail"]) / self.target.name
        (source / "old.yaml").unlink()
        (source / "old.yaml").symlink_to(self.target / "old.yaml")
        self.assertNotEqual(self.shell("rollback", self.record["id"]).returncode, 0)
        self.assert_unchanged()

    def test_ledger_failure_restores_original(self):
        with patch.object(rollback, "append_record", side_effect=OSError("injected ledger failure")):
            with self.assertRaises(OSError):
                self.run_helper()
        self.assert_unchanged()

    def test_pending_journal_blocks_reentry_without_mutation(self):
        marker = rollback.pending_path(self.target)
        marker.write_text('{"transaction_id": "interrupted-test"}')
        result = self.shell("rollback", self.record["id"])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("禁止重入", result.stderr)
        self.assert_unchanged()
        self.assertTrue(marker.exists())
        self.assertNotEqual(self.shell("snapshot", self.component).returncode, 0)

    def test_process_exit_between_renames_keeps_durable_recovery_marker(self):
        # Test process exits immediately after the first rename, as with kill.
        program = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import fleet_rollback as r
replace = os.replace
target = Path(sys.argv[5])
def interrupt(source, dest):
    replace(source, dest)
    if Path(source) == target:
        os._exit(77)
r.os.replace = interrupt
r.rollback(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4],
           target, sys.argv[6], Path(sys.argv[7]))
"""
        result = subprocess.run([sys.executable, "-c", program, str(TOOLS), str(self.ledger),
                                 str(self.snapshots), self.component, str(self.target),
                                 self.record["id"], str(self.verifier)], timeout=15)
        self.assertEqual(result.returncode, 77)
        self.assertFalse(self.target.exists())
        marker = rollback.pending_path(self.target)
        journal = json.loads(marker.read_text())
        self.assertEqual(journal["snapshot_id"], self.record["id"])
        self.assertEqual(rollback.digest(Path(journal["previous"])), self.current)
        self.assertEqual(rollback.digest(Path(journal["staged"])), self.expected)
        self.assertTrue(all(row["action"] != "rollback" for row in self.rows()))
        retry = self.shell("rollback", self.record["id"])
        self.assertNotEqual(retry.returncode, 0)
        self.assertIn("禁止重入", retry.stderr)
        self.assertFalse(self.target.exists())
        self.assertTrue(marker.exists())

    def test_positive_exact_restore_and_readback(self):
        result = self.shell("rollback", self.record["id"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("读回验证", result.stdout)
        self.assertEqual(rollback.digest(self.target), self.expected)
        self.assertFalse((self.target / "new.yaml").exists())
        self.assertTrue((self.target / "empty-dir").is_dir())
        row = self.rows()[-1]
        self.assertEqual(row["action"], "rollback")
        self.assertEqual(row["snapshot_id"], self.record["id"])
        self.assertEqual(row["fingerprint"], self.expected)
        self.assertEqual(row["previous_fingerprint"], self.current)
        self.assertEqual(rollback.digest(Path(row["previous_config"])), self.current)
        self.assertFalse(rollback.pending_path(self.target).exists())

    def test_positive_file_cli_snapshot_and_rollback(self):
        target = self.target.parent / "prometheus.yml"
        target.write_text("old")
        result = self.shell("snapshot", "prometheus")
        self.assertEqual(result.returncode, 0, result.stderr)
        row = self.rows()[-1]
        target.write_text("new")
        result = self.shell("rollback", row["id"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(target.read_text(), "old")


if __name__ == "__main__":
    unittest.main()
