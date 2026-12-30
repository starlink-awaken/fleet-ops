"""Contract tests for tools/fleet-tailscale-guard.sh (mocked tailscale & ssh, no network)."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "tools" / "fleet-tailscale-guard.sh"

HOSTS_TOML = """\
[[host]]
id = "bot-02"
access_name = "unit-bot-02"
tailnet_name = "unit-bot-02"
tailnet_ip = "100.82.35.75"
lan_ip = "192.168.77.22"
ssh_user = "root"
os = "linux"

[[host]]
id = "mac-x"
access_name = "unit-mac-09"
tailnet_name = "unit-mac-09"
tailnet_ip = "100.85.99.99"
lan_ip = "192.168.77.209"
ssh_user = "xiamingxing"
os = "macos"
"""

FAKE_TS = """#!/usr/bin/env python3
import json
peers = [
    {"HostName": "unit-bot-02", "DNSName": "unit-bot-02.starling-lungfish.ts.net"},
    {"HostName": "unit-mac-09", "DNSName": "unit-mac-09.starling-lungfish.ts.net"},
]
print(json.dumps({"Peer": {f"id{i}": p for i, p in enumerate(peers)}}))
"""

FAKE_SSH = r"""#!/usr/bin/env python3
import json, os, sys

args = sys.argv[1:]
target = next(a for a in args if "@" in a and not a.startswith("ProxyCommand") and ":" not in a)
user, ip = target.split("@", 1)
script = sys.stdin.read()
log_path = os.environ["FAKE_CALLS"]
scen = json.load(open(os.environ["FAKE_SCENARIO"]))
cfg = scen.get(ip, {})

rec = {"user": user, "ip": ip, "is_probe": "STATE:STOPPED" in script, "is_restart": "systemctl restart tailscaled" in script or "launchctl kickstart" in script}
with open(log_path, "a") as f:
    f.write(json.dumps(rec) + "\n")

if rec["is_restart"]:
    if cfg.get("restart_ok", True):
        print("RECOVERED")
        sys.exit(0)
    print("FAILED")
    sys.exit(1)
else:
    # Probe response per channel ip from scenario mapping
    print(cfg.get("probe", "STATE:RUNNING:500"))
"""


class TailscaleGuardTests(unittest.TestCase):
    def run_guard(self, scenario: dict, extra_args: list[str] | None = None):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            (t / "inventory").mkdir()
            (t / "inventory" / "hosts.toml").write_text(HOSTS_TOML)
            ts_bin = t / "fake-ts"
            ts_bin.write_text(FAKE_TS)
            ts_bin.chmod(0o755)
            ssh_bin = t / "fake-ssh"
            ssh_bin.write_text(FAKE_SSH)
            ssh_bin.chmod(0o755)
            scen_file = t / "scenario.json"
            scen_file.write_text(json.dumps(scenario))
            calls_file = t / "calls.jsonl"
            log_file = t / "guard.jsonl"
            state_dir = t / "state"
            env = dict(os.environ)
            env.update({
                "FLEET_OPS_REPO": str(t),
                "TS_GUARD_TS_BIN": str(ts_bin),
                "TS_GUARD_SSH_BIN": str(ssh_bin),
                "TS_GUARD_LOG": str(log_file),
                "TS_GUARD_STATE_DIR": str(state_dir),
                "TS_GUARD_RUN_SELF": "0",
                "TS_GUARD_JUMP": "xiamingxing@100.124.50.75",
                "FAKE_SCENARIO": str(scen_file),
                "FAKE_CALLS": str(calls_file),
            })
            syntax = subprocess.run(["/bin/bash", "-n", str(SCRIPT)], capture_output=True, text=True)
            self.assertEqual(syntax.returncode, 0, msg=syntax.stderr)
            r = subprocess.run(
                ["/bin/bash", str(SCRIPT)] + (extra_args or []),
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(r.returncode, 0, msg=f"stderr={r.stderr}\nstdout={r.stdout}")
            logs = [json.loads(l) for l in log_file.read_text().splitlines() if l.strip()] if log_file.exists() else []
            calls = [json.loads(l) for l in calls_file.read_text().splitlines() if l.strip()] if calls_file.exists() else []
            return logs, calls, state_dir

    def test_recovers_offline_linux_bot_over_lan_with_root_user(self):
        scen = {"192.168.77.22": {"probe": "STATE:OFFLINE:Running:900"}}
        logs, calls, _ = self.run_guard(scen, ["--only", "unit-bot-02"])
        rec = [l for l in logs if l.get("node") == "unit-bot-02"]
        self.assertEqual(len(rec), 1)
        self.assertEqual(rec[0]["status"], "recovered", msg=str(rec))
        self.assertEqual(rec[0]["channel"], "lan")
        self.assertTrue(all(c["user"] == "root" for c in calls))
        self.assertTrue(all(c["ip"] == "192.168.77.22" for c in calls), msg=f"restarted over non-LAN: {calls}")
        self.assertTrue(any(c["is_restart"] for c in calls))

    def test_healthy_running_node_is_not_restarted(self):
        scen = {"192.168.77.22": {"probe": "STATE:RUNNING:800"}}
        logs, calls, _ = self.run_guard(scen, ["--only", "unit-bot-02"])
        rec = [l for l in logs if l.get("node") == "unit-bot-02"][0]
        self.assertEqual(rec["status"], "up")
        self.assertFalse(any(c["is_restart"] for c in calls))

    def test_stopped_process_recovers(self):
        scen = {"192.168.77.22": {"probe": "STATE:STOPPED:0"}}
        logs, calls, _ = self.run_guard(scen, ["--only", "unit-bot-02"])
        rec = [l for l in logs if l.get("node") == "unit-bot-02"][0]
        self.assertEqual(rec["status"], "recovered")
        self.assertTrue(any(c["is_restart"] for c in calls))

    def test_startup_grace_prevents_immediate_restart(self):
        scen = {"192.168.77.22": {"probe": "STATE:OFFLINE:Running:30"}}
        logs, calls, _ = self.run_guard(scen, ["--only", "unit-bot-02"])
        rec = [l for l in logs if l.get("node") == "unit-bot-02"][0]
        self.assertEqual(rec["status"], "starting-grace")
        self.assertFalse(any(c["is_restart"] for c in calls))

    def test_dry_run_does_not_restart_or_write_cooldown(self):
        scen = {"192.168.77.22": {"probe": "STATE:OFFLINE:Running:900"}}
        logs, calls, sdir = self.run_guard(scen, ["--only", "unit-bot-02", "--dry-run"])
        rec = [l for l in logs if l.get("node") == "unit-bot-02"][0]
        self.assertEqual(rec["status"], "would_recover")
        self.assertTrue(rec.get("dry_run"))
        self.assertFalse(any(c["is_restart"] for c in calls))
        self.assertFalse((sdir / "cooldown-unit-bot-02").exists())

    def test_never_restarts_over_tailnet_when_lan_unreachable(self):
        scen = {
            "192.168.77.22": {"probe": "UNREACHABLE"},
            "100.82.35.75": {"probe": "STATE:OFFLINE:Running:900"},
        }
        # fake ssh prints UNREACHABLE literally -> no STATE line so falls through
        logs, calls, _ = self.run_guard(scen, ["--only", "unit-bot-02"])
        rec = [l for l in logs if l.get("node") == "unit-bot-02"][0]
        self.assertEqual(rec["status"], "needs-lan-channel")
        self.assertFalse(any(c["is_restart"] for c in calls))

    def test_discovers_multiple_peers_without_excluding_unit_bot_by_wrong_prefix(self):
        scen = {
            "192.168.77.22": {"probe": "STATE:RUNNING:500"},
            "192.168.77.209": {"probe": "STATE:RUNNING:500"},
        }
        logs, calls, _ = self.run_guard(scen)
        nodes = {l["node"]: l["status"] for l in logs if l.get("node", "").startswith("unit-")}
        self.assertEqual(nodes, {"unit-bot-02": "up", "unit-mac-09": "up"}, msg=str(logs))


if __name__ == "__main__":
    unittest.main()
