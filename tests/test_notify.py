import os
import sys
import tempfile
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
