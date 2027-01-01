"""Process-boundary recovery tests for the fleet alert store."""
import gzip
import json
import os
import stat
import subprocess
import sys
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import rotate_logs  # noqa: E402
DRIVER = r"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
import notify
import rotate_logs

state = Path(os.environ["FLEET_OPS_STATE"])
action, interruption = sys.argv[2:]
if interruption:
    try:
        import alert_store
    except ModuleNotFoundError:
        def omit_event(*args, **kwargs):
            os._exit(73)
        notify._event = omit_event
    else:
        if interruption == "before_state":
            replace = alert_store._replace
            def interrupt_replace(path, content, mode):
                if path.name == "alerts.json":
                    os._exit(73)
                replace(path, content, mode)
            alert_store._replace = interrupt_replace
        append = alert_store._append_event
        def interrupt(fd, suffix):
            if interruption == "partial":
                os.write(fd, suffix[:len(suffix) // 2])
                os.fsync(fd)
            if interruption == "full":
                append(fd, suffix)
            os._exit(73)
        alert_store._append_event = interrupt

def deliver(channel, title, body):
    with (state / "fake-delivery-count").open("a") as fixture:
        fixture.write(channel + "\n")
    return f"{channel}-ok"

if action in ("initial", "retry"):
    routes = {"severity": {"crit": {"channels": ["log", "push"]}},
              "cooldown_seconds": {"crit": 600}, "policy": {"push_tiers": ["T0"]}}
    result = notify.send("hub", "disk", "crit", "测试中断恢复", now=1000 if action=="initial" else 1010,
                         hosts=[{"id": "hub", "tier": "T0"}], routes=routes, deliver=deliver)
    print(result["action"])
elif action == "silence":
    notify.silence("hub/disk", 30, now=1020)
elif action == "resolve":
    print(notify.resolve("hub", "disk", now=1020))
elif action == "rotate":
    print(rotate_logs.rotate(state / "events.jsonl", 0, 1))
elif action == "recover":
    sys.argv = ["notify.py", "recover"]
    raise SystemExit(notify.main())
"""


class AlertStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        self.events = self.state / "events.jsonl"
        self.alerts = self.state / "alerts.json"
        self.journal = self.state / ".alerts.pending.json"

    def child(self, action, interruption="", expected=0):
        env = dict(os.environ, FLEET_OPS_STATE=str(self.state), FLEET_OPS_CONFIG=str(self.state))
        result = subprocess.run([sys.executable, "-I", "-B", "-c", DRIVER, str(TOOLS), action, interruption],
                                env=env, capture_output=True, text=True, timeout=8, check=False)
        if expected is not None:
            self.assertEqual(result.returncode, expected, result.stderr)
        return result

    def read_actions(self, path=None):
        return [json.loads(line)["action"] for line in (path or self.events).read_text().splitlines()]

    def test_restart_does_not_repeat_delivery_and_restores_missing_log_entry(self):
        self.child("initial", "missing", expected=73)
        self.assertEqual(self.child("retry").stdout.strip(), "cooldown")
        self.assertTrue(self.events.exists(), "retry lost the event after state was already saved")
        self.assertEqual(self.read_actions(), ["sent"])
        self.assertEqual((self.state / "fake-delivery-count").read_text().splitlines(), ["push"])
        self.assertEqual(json.loads(self.alerts.read_bytes())["hub/disk"]["count"], 2)
        self.assertFalse(self.journal.exists())

    def test_partial_utf8_record_is_completed_without_a_second_event(self):
        self.child("initial", "partial", expected=73)
        self.assertEqual(self.child("retry").stdout.strip(), "cooldown")
        self.assertEqual(self.read_actions(), ["sent"])
        self.assertIn("测试中断恢复", self.events.read_text())
        self.assertEqual((self.state / "fake-delivery-count").read_text().splitlines(), ["push"])

    def test_complete_record_is_recognized_after_crash_before_cleanup(self):
        self.child("initial", "full", expected=73)
        self.assertEqual(self.child("retry").stdout.strip(), "cooldown")
        self.assertEqual(self.read_actions(), ["sent"])

    def test_rotator_recovers_pending_append_before_copytruncate(self):
        self.child("initial", "missing", expected=73)
        self.assertEqual(self.child("rotate").stdout.strip(), "True")
        self.assertEqual(self.events.read_bytes(), b"")
        with gzip.open(self.state / "events.jsonl.1.gz", "rt") as archive:
            self.assertEqual([json.loads(line)["action"] for line in archive], ["sent"])
        self.assertFalse(self.journal.exists())

    def test_alert_rotation_syncs_archive_and_directory_before_active_log_truncation(self):
        original = b'{"key":"existing"}\n'
        self.events.write_bytes(original)
        archive = self.state / "events.jsonl.1.gz"
        calls = []
        fsync = os.fsync

        def observe_sync(fd):
            info = os.fstat(fd)
            if stat.S_ISDIR(info.st_mode):
                self.assertTrue(archive.is_file())
                self.assertEqual(self.events.read_bytes(), original)
                calls.append("directory before truncate")
            elif os.pread(fd, 2, 0) == b"\x1f\x8b":
                self.assertEqual(self.events.read_bytes(), original)
                calls.append("archive before truncate")
            elif info.st_ino == self.events.stat().st_ino and info.st_size == 0:
                calls.append("active log after truncate")
            fsync(fd)

        with patch.object(os, "fsync", side_effect=observe_sync):
            self.assertTrue(rotate_logs.rotate(self.events, 0, 1))
        self.assertEqual(calls, ["archive before truncate", "directory before truncate", "active log after truncate"])
        self.assertEqual(gzip.decompress(archive.read_bytes()), original)

    def test_nonalert_rotation_keeps_existing_path(self):
        jobs = self.state / "jobs.jsonl"
        jobs.write_text('{"job":"some"}\n')
        with patch.object(os, "fsync") as sync:
            self.assertTrue(rotate_logs.rotate(jobs, 0, 1))
            sync.assert_not_called()
        self.assertEqual(jobs.read_bytes(), b"")

    def test_incompatible_log_inode_or_suffix_keeps_journal_for_reconciliation(self):
        self.child("initial", "partial", expected=73)
        self.assertTrue(self.journal.exists())
        original = self.events.read_bytes()
        with self.events.open("ab") as output:
            output.write(b"unrelated")
        alerts_before = self.alerts.read_bytes()
        self.assertNotEqual(self.child("retry", expected=None).returncode, 0)
        self.assertEqual(self.events.read_bytes(), original + b"unrelated")
        self.assertEqual(self.alerts.read_bytes(), alerts_before)
        self.assertTrue(self.journal.exists())
        replacement = self.state / "replacement"
        replacement.write_bytes(original)
        replacement.replace(self.events)
        self.assertNotEqual(self.child("recover", expected=None).returncode, 0)
        self.assertEqual(self.events.read_bytes(), original)
        self.assertTrue(self.journal.exists())

    def test_committed_journal_survives_crash_before_state_was_written(self):
        self.child("initial", "before_state", expected=73)
        self.assertFalse(self.alerts.exists())
        self.assertEqual(self.journal.stat().st_mode & 0o777, 0o600)
        self.child("recover")
        self.assertEqual(json.loads(self.alerts.read_text())["hub/disk"]["status"], "firing")
        self.assertEqual(self.read_actions(), ["sent"])

    def test_event_checksum_rejects_valid_json_with_damaged_transaction(self):
        self.child("initial", "missing", expected=73)
        pending = json.loads(self.journal.read_bytes())
        pending["event"]["action"] = "resolved"
        self.journal.write_text(json.dumps(pending))
        self.assertNotEqual(self.child("recover", expected=None).returncode, 0)
        self.assertEqual(self.events.read_bytes(), b"")
        self.assertTrue(self.journal.exists())

    def test_existing_projection_modes_are_preserved(self):
        self.child("initial")
        self.alerts.chmod(0o644)
        self.events.chmod(0o644)
        self.child("silence", "partial", expected=73)
        self.assertEqual(self.journal.stat().st_mode & 0o777, 0o600)
        self.child("recover")
        self.assertEqual(self.alerts.stat().st_mode & 0o777, 0o644)
        self.assertEqual(self.events.stat().st_mode & 0o777, 0o644)

    def test_missing_or_changed_alert_state_does_not_overwrite_unrelated_state(self):
        self.child("initial", "missing", expected=73)
        self.alerts.write_text('{"new-key":{"status":"firing"}}')
        self.assertNotEqual(self.child("retry", expected=None).returncode, 0)
        self.assertEqual(json.loads(self.alerts.read_text()), {"new-key": {"status": "firing"}})
        self.assertTrue(self.journal.exists())

    def test_manual_action_and_cli_recover_use_same_journal(self):
        self.child("initial")
        self.child("silence", "partial", expected=73)
        self.assertTrue(self.journal.exists())
        self.child("recover")
        self.child("recover")
        self.assertFalse(self.journal.exists())
        self.assertEqual(json.loads(self.alerts.read_text())["hub/disk"]["silenced_until"], 1050)
        self.child("resolve", "full", expected=73)
        self.assertEqual(self.child("resolve").stdout.strip(), "False")
        self.assertEqual(self.read_actions(), ["sent", "silence", "resolved"])

    def test_insecure_or_malformed_pending_transaction_refuses_mutations(self):
        self.journal.write_text("broken JSON")
        self.journal.chmod(0o600)
        self.assertNotEqual(self.child("initial", expected=None).returncode, 0)
        self.assertFalse(self.alerts.exists())
        self.assertFalse((self.state / "fake-delivery-count").exists())
        self.assertEqual(self.journal.read_text(), "broken JSON")
        self.journal.unlink()
        protected = self.state / "protected"
        protected.write_text("{}")
        self.journal.symlink_to(protected)
        self.assertNotEqual(self.child("silence", expected=None).returncode, 0)
        self.assertEqual(protected.read_text(), "{}")
        self.assertTrue(self.journal.is_symlink())


if __name__ == "__main__":
    unittest.main()
