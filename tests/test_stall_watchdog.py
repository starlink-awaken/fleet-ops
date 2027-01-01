"""stall_watchdog 在 cron 极简 PATH 下的健壮性契约测试（2026-12-31）。"""
import json
import os
import subprocess
import sys
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import stall_watchdog  # noqa: E402


class StallWatchdogTests(unittest.TestCase):
    def test_peer_view_uses_resolved_tailscale_command(self):
        payload = json.dumps({"Peer": {"k1": {"HostName": "unit-hv-02", "Online": True, "LastSeen": "x"}}})
        cp = subprocess.CompletedProcess(args=[], returncode=0, stdout=payload, stderr="")
        with mock.patch.object(stall_watchdog, "tailscale_command",
                               return_value=["/opt/homebrew/bin/tailscale", "--socket=/tmp/ts.sock", "status", "--json"]) as tc, \
             mock.patch.object(stall_watchdog, "_run", return_value=cp) as run:
            got = stall_watchdog._peer_view()
        tc.assert_called_once_with("status", "--json", require_binary=False)
        self.assertNotEqual(run.call_args.args[0][0], "tailscale")
        self.assertEqual(got["unit-hv-02"]["online"], True)

    def test_peer_view_degrades_safely_on_missing_cli_timeout_and_bad_json(self):
        for effect in [
            FileNotFoundError("tailscale"),
            subprocess.TimeoutExpired(cmd=["tailscale"], timeout=15),
            OSError("boom"),
            subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="denied"),
            subprocess.CompletedProcess(args=[], returncode=0, stdout="not-json", stderr=""),
            subprocess.CompletedProcess(args=[], returncode=0, stdout="[]", stderr=""),
        ]:
            with mock.patch.object(stall_watchdog, "tailscale_command", return_value=["/x/tailscale", "status", "--json"]), \
                 mock.patch.object(stall_watchdog, "_run", side_effect=effect if isinstance(effect, Exception) else None,
                                   return_value=None if isinstance(effect, Exception) else effect):
                self.assertEqual(stall_watchdog._peer_view(), {})

    def test_peer_view_no_cli_returns_empty_without_running(self):
        with mock.patch.object(stall_watchdog, "tailscale_command", return_value=[]), \
             mock.patch.object(stall_watchdog, "_run") as run:
            self.assertEqual(stall_watchdog._peer_view(), {})
            run.assert_not_called()

    def test_ssh_check_catches_oserror(self):
        with mock.patch.object(stall_watchdog, "_run", side_effect=FileNotFoundError("ssh")):
            ok, detail, ver = stall_watchdog._ssh_check({"id": "x", "ssh": "root@127.0.0.1"})
        self.assertFalse(ok)
        self.assertIn("ssh-err", detail)
        self.assertEqual(ver, "")

    def test_peer_view_real_subprocess_under_cron_minimal_path(self):
        env = {"PATH": "/usr/bin:/bin", "HOME": os.environ.get("HOME", "/tmp")}
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); "
            "import stall_watchdog; r = stall_watchdog._peer_view(); "
            "assert isinstance(r, dict); print('MINIMAL_PATH_OK')"
        )
        r = subprocess.run([sys.executable, "-B", "-c", code, str(ROOT / "tools")],
                           env=env, capture_output=True, text=True, timeout=25)
        self.assertEqual(r.returncode, 0, f"stderr={r.stderr}")
        self.assertIn("MINIMAL_PATH_OK", r.stdout)


    def test_targets_tailnet_peer_matches_inventory_tailnet_name(self):
        import tomllib
        inv = tomllib.loads((ROOT / "inventory" / "hosts.toml").read_text(encoding="utf-8"))["host"]
        for t in stall_watchdog.TARGETS:
            matches = [h for h in inv if t["id"] in (h.get("id"), h.get("access_name")) or h.get("tailnet_name") == t["id"]]
            self.assertTrue(matches, f"target id 不在台账: {t['id']}")
            expected = matches[0].get("tailnet_name")
            self.assertEqual(t["tailnet_peer"], expected,
                             f"{t['id']} tailnet_peer 必须等于台账 tailnet_name({expected})")

    def test_ssh_check_requires_running_backendstate_when_present(self):
        def run_out(text):
            return subprocess.CompletedProcess([], 0, stdout=text, stderr="")
        with mock.patch.object(stall_watchdog, "_run", return_value=run_out("active\n1.104.7\nRunning\n")):
            self.assertTrue(stall_watchdog._ssh_check({"id": "x", "ssh": "root@127.0.0.1"})[0])
        with mock.patch.object(stall_watchdog, "_run", return_value=run_out("active\n1.104.7\nNeedsLogin\n")):
            ok, detail, _ = stall_watchdog._ssh_check({"id": "x", "ssh": "root@127.0.0.1"})
            self.assertFalse(ok)
            self.assertIn("NeedsLogin", detail)
        with mock.patch.object(stall_watchdog, "_run", return_value=run_out("active\n1.104.7\n")):
            self.assertTrue(stall_watchdog._ssh_check({"id": "x", "ssh": "root@127.0.0.1"})[0])


    def test_via_host_probe_wraps_whole_script_inside_pct_sh_c(self):
        import shlex
        captured = {}
        def fake_run(cmd, timeout):
            captured["cmd"] = cmd
            return subprocess.CompletedProcess(cmd, 0, stdout="active\n1.104.7\nRunning\n", stderr="")
        target = {"id": "x", "ssh": None, "via_host": "root@hv", "pct": "100"}
        with mock.patch.object(stall_watchdog, "_run", side_effect=fake_run):
            ok, _, _ = stall_watchdog._ssh_check(target)
        self.assertTrue(ok)
        inner = captured["cmd"][-1]
        toks = shlex.split(inner)
        self.assertEqual(toks[:7 - 1], ["pct", "exec", "100", "--", "sh", "-c"])
        self.assertEqual(len(toks), 7)
        script = toks[6]
        self.assertIn("systemctl is-active tailscaled", script)
        self.assertIn("BackendState", script)


if __name__ == "__main__":
    unittest.main()
