"""Tests for tools/fleet-net-heal.sh under mocked commands and minimal PATH."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "tools" / "fleet-net-heal.sh"

FAKE_TS = """#!/usr/bin/env python3
import json
peers = [
    {"DNSName": "unit-bot-02.starling-lungfish.ts.net", "TailscaleIPs": ["100.82.35.75"]},
    {"DNSName": "unit-unknown-9.starling-lungfish.ts.net", "TailscaleIPs": ["100.99.99.99"]},
]
print(json.dumps({"Peer": {"a": peers[0], "b": peers[1]}}))
"""

FAKE_CURL = """#!/bin/bash
# curl down for .22 probe, down elsewhere -> simulate metrics check failure for test target
exit 1
"""

FAKE_SSH = r"""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
target = next(a for a in args if "@" in a and not a.startswith("ProxyCommand"))
user, ip = target.split("@", 1)
script = sys.argv[-1]
with open(os.environ["FAKE_CALLS"], "a") as f:
    f.write(json.dumps({"user": user, "ip": ip, "restart": "nohup" in script}) + "\n")
if "pgrep" in script:
    sys.exit(1)  # process not running
if "nohup" in script:
    print("# HELP node_up Node exporter alive")
    sys.exit(0)
sys.exit(0)
"""


class NetHealTests(unittest.TestCase):
    def run_heal(self, extra_args=None):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            ts = t / "ts"; ts.write_text(FAKE_TS); ts.chmod(0o755)
            cu = t / "curl"; cu.write_text(FAKE_CURL); cu.chmod(0o755)
            ss = t / "ssh"; ss.write_text(FAKE_SSH); ss.chmod(0o755)
            log_dir = t / "state"
            env = dict(os.environ)
            env["PATH"] = "/usr/bin:/bin"  # LaunchAgent minimal PATH
            env.update({
                "NET_HEAL_TS_BIN": str(ts),
                "NET_HEAL_CURL_BIN": str(cu),
                "NET_HEAL_SSH_BIN": str(ss),
                "NET_HEAL_LOG_DIR": str(log_dir),
                "FLEET_OPS_REPO": str(t),  # nonexistent tools dir -> chlog no-op safely
                "NET_HEAL_JUMP": "",
                "FAKE_CALLS": str(t / "calls.jsonl"),
            })
            # ensure no cred files path issues by letting defaults point to nonexistent in test HOME
            env["HOME"] = str(t)
            r = subprocess.run(["/bin/bash", str(SCRIPT)] + (extra_args or []),
                               env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, msg=f"stdout={r.stdout}\nstderr={r.stderr}")
            ev = [json.loads(l) for l in (log_dir / "net-heal.jsonl").read_text().splitlines()]
            calls = [json.loads(l) for l in (t / "calls.jsonl").read_text().splitlines()] if (t / "calls.jsonl").exists() else []
            return ev, calls

    def test_discovers_under_minimal_path_and_whitelist_unit_prefix_matches(self):
        ev, calls = self.run_heal(["--dry-run"])
        # bot-02 matched whitelist via unit- prefix -> would_restart via root@, not no_ssh_whitelist
        bot2 = [e for e in ev if e.get("node") == "unit-bot-02"]
        self.assertTrue(bot2, msg=str(ev))
        self.assertEqual(bot2[0]["status"], "would_restart", msg=str(bot2))
        self.assertTrue(any(c["user"] == "root" for c in calls), msg=str(calls))

    def test_non_whitelist_node_never_restarted(self):
        ev, calls = self.run_heal([])
        unk = [e for e in ev if e.get("node") == "unit-unknown-9"]
        self.assertTrue(unk)
        self.assertEqual(unk[0]["reason"], "no_ssh_whitelist")
        self.assertFalse(any("99.99.99.99" in c["ip"] for c in calls))


if __name__ == "__main__":
    unittest.main()
