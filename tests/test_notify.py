import gzip
import json
import multiprocessing
import os
import sys
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from queue import Empty
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import notify  # noqa: E402

ROUTES = {
    "severity": {"info": {"channels": ["log"]}, "warn": {"channels": ["log", "swiftbar"]},
                 "crit": {"channels": ["log", "swiftbar", "push"]}},
    "cooldown_seconds": {"info": 0, "warn": 3600, "crit": 600},
    "policy": {"push_tiers": ["T0", "T1"]},
}
HOSTS = [{"id": "hub", "aliases": [], "tier": "T0"}, {"id": "edge", "aliases": ["e"], "tier": "T2"}]


class NotifyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FLEET_OPS_STATE"] = self.tmp.name
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()
        os.environ.pop("FLEET_OPS_STATE", None)

    def deliver(self, name, title, body):
        self.calls.append((name, title))
        return f"{name}-ok"

    def send(self, host, sev, now, check="disk", msg="m"):
        return notify.send(host, check, sev, msg, now=now, hosts=HOSTS, routes=ROUTES, deliver=self.deliver)

    def test_crit_on_t0_pushes(self):
        r = self.send("hub", "crit", 1000)
        self.assertEqual((r["action"], r["effective_severity"]), ("sent", "crit"))
        self.assertEqual(self.calls, [("push", "[CRIT] hub/disk")])

    def test_crit_on_t2_downgraded_and_not_pushed(self):
        r = self.send("edge", "crit", 1000)
        self.assertEqual(r["effective_severity"], "warn")
        self.assertEqual(self.calls, [])

    def test_alias_resolves_to_tier(self):
        self.assertEqual(self.send("e", "crit", 1000)["effective_severity"], "warn")

    def test_cooldown_suppresses_repeat(self):
        self.send("hub", "crit", 1000)
        self.assertEqual(self.send("hub", "crit", 1300)["action"], "cooldown")
        self.assertEqual(len(self.calls), 1)

    def test_resend_after_cooldown(self):
        self.send("hub", "crit", 1000)
        self.assertEqual(self.send("hub", "crit", 1700)["action"], "sent")
        self.assertEqual(len(self.calls), 2)

    def test_escalation_bypasses_cooldown(self):
        self.send("hub", "warn", 1000)
        r = self.send("hub", "crit", 1010)
        self.assertEqual(r["action"], "sent")
        self.assertEqual(len(self.calls), 1)  # warn 不走外部通道,crit 走 push

    def test_silence_suppresses_then_expires(self):
        self.send("hub", "crit", 1000)
        notify.silence("hub/disk", 3600, now=1100)
        self.assertEqual(self.send("hub", "crit", 2000)["action"], "silenced")
        self.assertEqual(self.send("hub", "crit", 5000)["action"], "sent")

    def test_resolve_then_refire_sends_immediately(self):
        self.send("hub", "crit", 1000)
        self.assertTrue(notify.resolve("hub", "disk", now=1100))
        self.assertEqual(self.send("hub", "crit", 1200)["action"], "sent")

    def test_resolve_when_not_firing(self):
        self.assertFalse(notify.resolve("hub", "nothing"))

    def test_unconfigured_external_channel_is_visible_not_silent(self):
        os.environ["FLEET_OPS_CONFIG"] = self.tmp.name  # 空目录:没有 channels.toml
        try:
            r = notify.send("hub", "disk", "crit", "m", now=1, hosts=HOSTS, routes=ROUTES)
        finally:
            os.environ.pop("FLEET_OPS_CONFIG")
        self.assertIn("push-unconfigured", r["delivered"])

    def _channel(self, script: str, ok_match: str | None = None) -> None:
        cfg = Path(self.tmp.name) / "cfg"
        cfg.mkdir(exist_ok=True)
        lines = [f'[push]', f'argv = ["/bin/sh", "-c", {script!r}, "x", "{{title}}", "{{body}}"]']
        if ok_match:
            lines.append(f'ok_match = "{ok_match}"')
        (cfg / "channels.toml").write_text("\n".join(lines))
        os.environ["FLEET_OPS_CONFIG"] = str(cfg)

    def test_ok_match_detects_scripts_that_always_exit_zero(self):
        try:
            self._channel("echo 失败; exit 0", ok_match="✅")
            self.assertEqual(notify.run_external("push", "t", "b"), "push-failed")
            self._channel("echo ✅ 已推送; exit 0", ok_match="✅")
            self.assertEqual(notify.run_external("push", "t", "b"), "push-ok")
        finally:
            os.environ.pop("FLEET_OPS_CONFIG", None)

    def test_nonzero_exit_is_reported(self):
        try:
            self._channel("exit 3")
            self.assertEqual(notify.run_external("push", "t", "b"), "push-rc3")
        finally:
            os.environ.pop("FLEET_OPS_CONFIG", None)

    def test_args_are_not_shell_interpreted(self):
        # 标题里的 shell 元字符必须原样作为参数,不能被执行
        out = Path(self.tmp.name) / "out"
        try:
            self._channel(f'printf %s "$1" > {out}')
            notify.run_external("push", "$(touch /tmp/pwned-fleet-ops); `id`", "b")
        finally:
            os.environ.pop("FLEET_OPS_CONFIG", None)
        self.assertEqual(out.read_text(), "$(touch /tmp/pwned-fleet-ops); `id`")
        self.assertFalse(Path("/tmp/pwned-fleet-ops").exists())

    def test_digest_window(self):
        self.send("hub", "warn", 1000)
        self.assertEqual(len(notify.digest(1, now=1000 + 3000)), 1)
        self.assertEqual(len(notify.digest(1, now=1000 + 4000)), 0)

    def test_parse_duration(self):
        self.assertEqual(notify.parse_duration("2h"), 7200)
        self.assertEqual(notify.parse_duration("90"), 90)


def concurrent_send(state, check, now, outcome, started, delivering, release, result):
    os.environ["FLEET_OPS_STATE"] = str(state)
    called = []

    def deliver(name, title, body):
        called.append(name)
        delivering.set()
        if release is not None and not release.wait(10):
            raise TimeoutError("test did not release delivery")
        return f"{name}-{outcome}"

    started.set()
    reply = notify.send("hub", check, "crit", "m", now=now,
                        hosts=HOSTS, routes=ROUTES, deliver=deliver)
    result.put((reply["action"], called))


def concurrent_action(state, action, check, started, result):
    os.environ["FLEET_OPS_STATE"] = str(state)
    started.set()
    if action == "resolve":
        result.put(notify.resolve("hub", check, now=1200))
    else:
        result.put(notify.silence(f"hub/{check}", 3600, now=1200))


def concurrent_rotation(state, copied, release, result):
    import rotate_logs

    # The log target can be absolute and outside the process's default state root.
    os.environ["FLEET_OPS_STATE"] = str(state / "unrelated")
    original_copy = rotate_logs.shutil.copyfileobj

    def pause_after_copy(*args):
        original_copy(*args)
        copied.set()
        if not release.wait(10):
            raise TimeoutError("test did not release rotation")

    rotate_logs.shutil.copyfileobj = pause_after_copy
    result.put(rotate_logs.rotate(state / "events.jsonl", 0, 1))


class NotifyConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name)
        self.ctx = multiprocessing.get_context("spawn")

    def start(self, target, *args):
        process = self.ctx.Process(target=target, args=(self.state, *args))
        process.start()
        self.addCleanup(self.stop, process)
        return process

    @staticmethod
    def stop(process):
        if process.is_alive():
            process.terminate()
        process.join(5)
        if not process.is_alive():
            process.close()

    def finish(self, process, result, expected):
        self.assertEqual(result.get(timeout=5), expected)
        process.join(5)
        self.assertEqual(process.exitcode, 0)

    def sender(self, check="disk", now=1000, outcome="ok", hold=False):
        started, delivering = self.ctx.Event(), self.ctx.Event()
        release = self.ctx.Event() if hold else None
        result = self.ctx.Queue()
        self.addCleanup(result.close)
        process = self.start(concurrent_send, check, now, outcome,
                             started, delivering, release, result)
        self.assertTrue(started.wait(5))
        return process, delivering, release, result

    def alert_state(self):
        return json.loads((self.state / "alerts.json").read_text())

    def events(self, path=None):
        return [json.loads(line) for line in
                (path or (self.state / "events.jsonl")).read_text().splitlines()]

    def test_unreadable_alert_state_cannot_be_replaced_with_one_key(self):
        alerts = self.state / "alerts.json"
        alerts.write_text("incomplete")
        with patch.dict(os.environ, {"FLEET_OPS_STATE": str(self.state)}):
            with self.assertRaises(ValueError):
                notify.silence("hub/disk", 3600, now=1200)
        self.assertEqual(alerts.read_text(), "incomplete")
        self.assertFalse((self.state / "events.jsonl").exists())

    def test_alert_state_lock_refuses_a_symlink(self):
        protected = self.state / "protected"
        protected.write_text("intact")
        (self.state / ".alerts.lock").symlink_to(protected)
        with patch.dict(os.environ, {"FLEET_OPS_STATE": str(self.state)}):
            with self.assertRaises(OSError):
                notify.silence("hub/disk", 3600, now=1200)
        self.assertEqual(protected.read_text(), "intact")
        self.assertFalse((self.state / "alerts.json").exists())

    def test_same_key_has_one_delivery_and_preserves_both_samples(self):
        first, sending, release, first_result = self.sender(hold=True)
        self.assertTrue(sending.wait(5))
        second, duplicate, _, second_result = self.sender(now=1001)
        self.assertFalse(duplicate.wait(0.5))
        release.set()
        self.finish(first, first_result, ("sent", ["push"]))
        self.finish(second, second_result, ("cooldown", []))
        self.assertEqual(self.alert_state()["hub/disk"]["count"], 2)
        self.assertEqual([row["action"] for row in self.events()], ["sent"])

    def test_slow_delivery_does_not_block_a_different_key_or_erase_it(self):
        first, sending, release, first_result = self.sender(hold=True)
        self.assertTrue(sending.wait(5))
        second, _, _, second_result = self.sender("time", now=1001)
        self.finish(second, second_result, ("sent", ["push"]))
        release.set()
        self.finish(first, first_result, ("sent", ["push"]))
        self.assertEqual(set(self.alert_state()), {"hub/disk", "hub/time"})
        self.assertEqual({row["key"] for row in self.events()}, {"hub/disk", "hub/time"})

    def test_manual_action_applies_after_in_flight_delivery(self):
        for action in ("resolve", "silence"):
            with self.subTest(action=action):
                first, sending, release, first_result = self.sender(action, hold=True)
                self.assertTrue(sending.wait(5))
                started, result = self.ctx.Event(), self.ctx.Queue()
                self.addCleanup(result.close)
                second = self.start(concurrent_action, action, action, started, result)
                self.assertTrue(started.wait(5))
                with self.assertRaises(Empty):
                    result.get(timeout=0.5)
                release.set()
                self.finish(first, first_result, ("sent", ["push"]))
                self.finish(second, result, True if action == "resolve" else None)
                entry = self.alert_state()[f"hub/{action}"]
                if action == "resolve":
                    self.assertEqual((entry["status"], entry["resolved_ts"]), ("resolved", 1200))
                else:
                    self.assertEqual(entry["silenced_until"], 4800)

    def test_failed_overlapping_send_is_throttled_and_can_retry(self):
        first, sending, release, first_result = self.sender(outcome="error", hold=True)
        self.assertTrue(sending.wait(5))
        second, duplicate, _, second_result = self.sender(now=1001)
        self.assertFalse(duplicate.wait(0.5))
        release.set()
        self.finish(first, first_result, ("delivery_failed", ["push"]))
        self.finish(second, second_result, ("retry_cooldown", []))
        retry, _, _, retry_result = self.sender(now=1061)
        self.finish(retry, retry_result, ("sent", ["push"]))
        entry = self.alert_state()["hub/disk"]
        self.assertEqual((entry["delivery_attempts"], entry["count"]), (2, 3))
        self.assertEqual([row["action"] for row in self.events()], ["delivery_failed", "sent"])

    def test_rotator_and_writer_preserve_events_on_both_sides_of_cutover(self):
        original = {"key": "existing"}
        (self.state / "events.jsonl").write_text(json.dumps(original) + "\n")
        copied, release = self.ctx.Event(), self.ctx.Event()
        rotation_result = self.ctx.Queue()
        self.addCleanup(rotation_result.close)
        rotation = self.start(concurrent_rotation, copied, release, rotation_result)
        self.assertTrue(copied.wait(5))
        sender, delivering, _, sender_result = self.sender()
        self.assertTrue(delivering.wait(5))
        with self.assertRaises(Empty):
            sender_result.get(timeout=0.5)
        release.set()
        self.finish(rotation, rotation_result, True)
        self.finish(sender, sender_result, ("sent", ["push"]))
        with gzip.open(self.state / "events.jsonl.1.gz", "rt") as archive:
            self.assertEqual([json.loads(line) for line in archive], [original])
        self.assertEqual([row["key"] for row in self.events()], ["hub/disk"])


if __name__ == "__main__":
    unittest.main()
