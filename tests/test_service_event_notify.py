"""Contract tests for local-only service event application."""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import notify

HOST = "infra-ops-01"
CHECK = "svc:probe:tcp"
KEY = f"{HOST}/{CHECK}"
STREAM = "123456781234423482341234567890ab"
OTHER_STREAM = "223456781234423482341234567890ab"


def event_id(seq, stream=STREAM):
    return f"infra-ops-01:{stream}:{seq}"


class ServiceEventNotify(unittest.TestCase):
    def setUp(self):
        state_dir = TemporaryDirectory()
        self.addCleanup(state_dir.cleanup)
        self.state = Path(state_dir.name)
        scoped = patch.dict(os.environ, {"FLEET_OPS_STATE": str(self.state)})
        scoped.start()
        self.addCleanup(scoped.stop)

    def apply(self, seq, action="OPEN", *, now=1000, stream=STREAM):
        return notify.apply_service_event(HOST, CHECK, action, "TIMEOUT", event_id(seq, stream), now=now)

    def state_bytes(self):
        return (self.state / "alerts.json").read_bytes(), (self.state / "events.jsonl").read_bytes()

    def entry(self):
        return json.loads((self.state / "alerts.json").read_text())[KEY]

    def events(self):
        path = self.state / "events.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def start_worker(self, mode):
        return subprocess.Popen(
            [sys.executable, "-B", "-c", """
import os
import sys
sys.path.insert(0, sys.argv[1])
import alert_store
import notify

if sys.argv[2] == "partial":
    def interrupted_append(fd, suffix):
        os.write(fd, suffix[:len(suffix)//2])
        os._exit(87)
    alert_store._append_event = interrupted_append

result = notify.apply_service_event(sys.argv[3], "svc:probe:tcp", "OPEN", "TIMEOUT", sys.argv[4], now=1000)
if sys.argv[2] == "normal":
    print(result["action"])
    sys.exit(0)
os._exit(86)
""", str(TOOLS), mode, HOST, event_id(1)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )

    def test_contract(self):
        self.assertTrue(hasattr(notify, "apply_service_event"), "local-only service event API is missing")

    def test_restart_after_alert_commit_replays_without_new_writes(self):
        with self.start_worker("committed") as child:
            _, errors = child.communicate(timeout=5)
            self.assertEqual(child.returncode, 86, errors)
        before = self.state_bytes()
        self.assertEqual(self.apply(1, now=1010)["action"], "duplicate")
        self.assertEqual(self.state_bytes(), before)
        self.assertEqual(self.entry()["last_service_event_id"], event_id(1))
        self.assertEqual([event["source_event_id"] for event in self.events()], [event_id(1)])
        self.assertEqual(self.entry()["delivered"], ["log", "swiftbar"])

    def test_pending_wal_recovery_repairs_one_partial_receipt(self):
        with self.start_worker("partial") as child:
            _, errors = child.communicate(timeout=5)
            self.assertEqual(child.returncode, 87, errors)
        self.assertTrue((self.state / ".alerts.pending.json").exists())
        self.assertEqual(self.apply(1, now=1010)["action"], "duplicate")
        self.assertFalse((self.state / ".alerts.pending.json").exists())
        self.assertEqual(self.entry()["last_service_event_id"], event_id(1))
        self.assertEqual([event["source_event_id"] for event in self.events()], [event_id(1)])

    def test_concurrent_same_id_delivers_once(self):
        with self.start_worker("normal") as first, self.start_worker("normal") as second:
            actions = []
            for child in (first, second):
                output, errors = child.communicate(timeout=5)
                self.assertEqual(child.returncode, 0, errors)
                actions.append(output.strip())
        self.assertCountEqual(actions, ["sent", "duplicate"])
        self.assertEqual([event["source_event_id"] for event in self.events()], [event_id(1)])

    def test_silence_and_regular_edits_preserve_the_watermark(self):
        notify.silence(KEY, 600, now=900)
        self.assertEqual(self.apply(1)["action"], "silenced")
        self.assertEqual(self.events()[-1]["source_event_id"], event_id(1))
        self.assertEqual(notify.send(HOST, CHECK, "info", "ordinary", now=1001)["action"], "silenced")
        notify.silence(KEY, 400, now=1002)
        self.assertEqual(self.entry()["last_service_event_id"], event_id(1))
        before = self.state_bytes()
        self.assertEqual(self.apply(1, now=1003)["action"], "duplicate")
        self.assertEqual(self.state_bytes(), before)

    def test_newer_open_in_cooldown_has_durable_receipt(self):
        self.assertEqual(self.apply(1)["action"], "sent")
        self.assertEqual(self.apply(2, now=1001)["action"], "cooldown")
        self.assertEqual(self.entry()["last_service_event_id"], event_id(2))
        self.assertEqual(self.entry()["delivery_attempts"], 1)
        self.assertEqual(self.events()[-1]["action"], "cooldown")
        self.assertEqual(self.events()[-1]["source_event_id"], event_id(2))

    def test_older_id_is_ignored_and_changed_stream_is_refused(self):
        self.assertEqual(self.apply(3)["action"], "sent")
        before = self.state_bytes()
        self.assertEqual(self.apply(2, "RESOLVE")["action"], "duplicate")
        with self.assertRaises(ValueError):
            self.apply(1, "RESOLVE", stream=OTHER_STREAM)
        self.assertEqual(self.state_bytes(), before)

    def test_resolution_and_no_change_both_acknowledge_once(self):
        self.assertEqual(self.apply(1, "RESOLVE")["action"], "no_change")
        self.assertEqual(self.events()[-1]["action"], "no_change")
        self.assertEqual(self.events()[-1]["source_event_id"], event_id(1))
        self.assertEqual(self.apply(1, "RESOLVE")["action"], "duplicate")
        self.assertEqual(self.apply(2, now=1001)["action"], "sent")
        self.assertEqual(self.apply(3, "RESOLVE", now=1002)["action"], "resolved")
        self.assertEqual(self.apply(3, "RESOLVE", now=1003)["action"], "duplicate")
        self.assertEqual(self.entry()["status"], "resolved")
        self.assertEqual(self.events()[-1]["source_event_id"], event_id(3))
        self.assertEqual(notify.resolve(HOST, CHECK, now=1004), False)

    def test_manual_resolution_preserves_service_event_watermark(self):
        self.assertEqual(self.apply(1)["action"], "sent")
        self.assertTrue(notify.resolve(HOST, CHECK, now=1001))
        before = self.state_bytes()
        self.assertEqual(self.apply(1, now=1002)["action"], "duplicate")
        self.assertEqual(self.state_bytes(), before)
        self.assertEqual(self.entry()["status"], "resolved")

    def test_external_route_drift_fails_without_any_ledger_write(self):
        config = {"severity": {"warn": {"channels": ["log", "swiftbar", "push"]}}}
        with patch.object(notify, "load_toml", return_value=config), \
             patch.object(notify, "local_config_dir", side_effect=AssertionError("external route")):
            with self.assertRaises(ValueError):
                self.apply(1)
        self.assertFalse((self.state / "alerts.json").exists())
        self.assertEqual(self.events(), [])

    def test_rejects_malformed_target_action_and_event_id(self):
        cases = [
            ("x/y", CHECK, "OPEN", event_id(1)),
            (HOST, "svc:p:bad-check", "OPEN", event_id(1)),
            ("wrong-host", "svc:feed-source", "OPEN", event_id(1)),
            (HOST, CHECK, "RUN", event_id(1)),
            (HOST, CHECK, "OPEN", event_id(0)),
            (HOST, CHECK, "OPEN", event_id("01")),
            (HOST, CHECK, "OPEN", event_id(1 << 63)),
            (HOST, CHECK, "OPEN", "other-host:" + STREAM + ":1"),
            (HOST, CHECK, "OPEN", event_id(1, STREAM.upper())),
        ]
        for host, check, action, ident in cases:
            with self.subTest(host=host, check=check, action=action, ident=ident):
                with self.assertRaises(ValueError):
                    notify.apply_service_event(host, check, action, "TIMEOUT", ident)
        self.assertFalse((self.state / "alerts.json").exists())
        self.assertEqual(self.events(), [])


if __name__ == "__main__":
    unittest.main()
