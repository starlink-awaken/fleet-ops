"""Contract tests for tools/fleet-tailscale-guard.sh (mocked tailscale & ssh, no network)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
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
ssh_keys = ["id_ed25519_um870"]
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
    {"HostName": "mobile-phone-99", "DNSName": "mobile-phone-99.starling-lungfish.ts.net"},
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

prior_probes = 0
if os.path.exists(log_path):
    for line in open(log_path):
        try:
            r = json.loads(line)
            if r.get("is_probe") and r.get("ip") == ip:
                prior_probes += 1
        except Exception:
            pass

keyf = args[args.index("-i") + 1] if "-i" in args else ""
rec = {"user": user, "ip": ip, "key": keyf, "is_probe": "STATE:STOPPED" in script, "is_restart": "systemctl restart tailscaled" in script or "launchctl kickstart" in script}
with open(log_path, "a") as f:
    f.write(json.dumps(rec) + "\n")

if rec["is_restart"]:
    if cfg.get("restart_ok", True):
        print("RECOVERED")
        sys.exit(0)
    print("FAILED")
    sys.exit(1)
else:
    seq = cfg.get("probe_seq")
    if seq:
        print(seq[min(prior_probes, len(seq) - 1)])
    else:
        print(cfg.get("probe", "STATE:RUNNING:500"))
"""


class TailscaleGuardTests(unittest.TestCase):
    def run_guard(self, scenario: dict, extra_args: list[str] | None = None):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            (t / "inventory").mkdir()
            (t / "inventory" / "hosts.toml").write_text(HOSTS_TOML)
            (t / "home" / ".ssh").mkdir(parents=True)
            for k in ("id_ed25519", "id_ed25519_um870"):
                (t / "home" / ".ssh" / k).write_text("fake-key", encoding="utf-8")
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
                "TS_GUARD_CONFIRM_DELAY": "0",
                "HOME": str(t / "home"),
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


    def test_peer_without_lan_ip_is_not_probed_or_restarted(self):
        scen = {
            "192.168.77.22": {"probe": "STATE:RUNNING:500"},
            "192.168.77.209": {"probe": "STATE:RUNNING:500"},
            "100.120.120.99": {"probe": "STATE:OFFLINE:NoState:999"},
        }
        logs, calls, _ = self.run_guard(scen)
        self.assertFalse(any(l.get("node") == "mobile-phone-99" for l in logs), f"无 lan_ip 设备不应进入守护探测: {logs}")
        self.assertFalse(any(c["ip"] == "100.120.120.99" for c in calls), f"无 lan_ip 设备不应被 SSH 探测: {calls}")

    def test_transient_offline_that_recovers_on_confirm_is_not_restarted(self):
        scen = {"192.168.77.22": {"probe_seq": ["STATE:OFFLINE:NoState:500", "STATE:RUNNING:900"]}}
        logs, calls, _ = self.run_guard(scen, ["--only", "unit-bot-02"])
        rec = [l for l in logs if l.get("node") == "unit-bot-02"]
        self.assertEqual(len(rec), 1, msg=str(rec))
        self.assertEqual(rec[0]["status"], "up")
        self.assertEqual(rec[0].get("note"), "offline-flicker-confirmed")
        self.assertFalse(any(c["is_restart"] for c in calls))

    def test_persistent_offline_recovers_after_confirm(self):
        scen = {"192.168.77.22": {"probe_seq": ["STATE:OFFLINE:NoState:500", "STATE:OFFLINE:NoState:500"]}}
        logs, calls, _ = self.run_guard(scen, ["--only", "unit-bot-02"])
        rec = [l for l in logs if l.get("node") == "unit-bot-02"]
        self.assertEqual(len(rec), 1)
        self.assertEqual(rec[0]["status"], "recovered")
        self.assertTrue(any(c["is_restart"] for c in calls))

    def test_real_probe_script_ignores_self_online_false_when_backend_running(self):
        body = SCRIPT.read_text(encoding="utf-8")
        probe_block = body.split("PROBE_SCRIPT=$(cat <<'REMOTE_PROBE'\n", 1)[1].split("\nREMOTE_PROBE", 1)[0]
        with tempfile.TemporaryDirectory() as td:
            bdir = Path(td) / "bin"
            bdir.mkdir()
            pgrep = bdir / "pgrep"; pgrep.write_text("#!/bin/sh\necho 99999\n"); pgrep.chmod(0o755)
            ts = bdir / "tailscale"
            ts.write_text('#!/bin/sh\necho "{\\"BackendState\\":\\"Running\\",\\"Self\\":{\\"Online\\":false}}"\n')
            ts.chmod(0o755)
            env = dict(os.environ, PATH=str(bdir) + ":/usr/bin:/bin")
            r = subprocess.run(["/bin/bash", "-c", probe_block], env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(r.stdout.startswith("STATE:RUNNING:"), f"BackendState=Running 时不得因 Self.Online=False 判 OFFLINE: {r.stdout}")


    def test_per_host_ssh_key_selected_from_inventory_and_fallback(self):
        scen = {
            "192.168.77.22": {"probe": "STATE:RUNNING:500"},
            "192.168.77.209": {"probe": "STATE:RUNNING:500"},
        }
        logs, calls, _ = self.run_guard(scen)
        bot_calls = [c for c in calls if c["ip"] == "192.168.77.22"]
        mac_calls = [c for c in calls if c["ip"] == "192.168.77.209"]
        self.assertTrue(bot_calls and all(c["key"].endswith("id_ed25519_um870") for c in bot_calls), f"应按台账选 um870 密钥: {bot_calls}")
        self.assertTrue(mac_calls and all(c["key"].endswith("id_ed25519") and not c["key"].endswith("id_ed25519_um870") for c in mac_calls),
                        f"未声明 ssh_keys 的节点应回落默认 id_ed25519: {mac_calls}")


if __name__ == "__main__":
    unittest.main()
