"""Tests for tools/fleet-guard-watchdog.sh semantic round & stale-verification monitoring."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "tools" / "fleet-guard-watchdog.sh"

FAKE_LAUNCHCTL = r"""#!/usr/bin/env python3
import json, os, sys, datetime
def now_iso():
    import time as _t
    return datetime.datetime.fromtimestamp(_t.time() + 60, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
args = sys.argv[1:]
with open(os.environ["FAKE_LC_CALLS"], "a") as f:
    f.write(json.dumps(args) + "\n")
if args and args[0] == "list":
    print('123\t0\tsh.brew.grafana')
    sys.exit(0)
if args and args[0] == "kickstart":
    label = args[-1].split("/")[-1]
    m = json.load(open(os.environ["FAKE_KICK_MAP"]))
    target = m.get(label)
    if target:
        now = now_iso()
        with open(target, "a") as fh:
            fh.write(json.dumps({"ts": now, "node": "node-a", "status": "up"}) + "\n")
            fh.write(json.dumps({"ts": now, "node": "_summary", "status": "up=1/down=0", "checked": 1}) + "\n")
    sys.exit(0)
sys.exit(0)
"""

FAKE_SLEEP = "#!/bin/sh\nexit 0\n"


def iso_now(offset_s: int = 0) -> str:
    return datetime.fromtimestamp(time.time() + offset_s, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def healthy_round(ts: str | None = None) -> str:
    ts = ts or iso_now()
    return (
        json.dumps({"ts": ts, "node": "node-a", "status": "up"}) + "\n"
        + json.dumps({"ts": ts, "node": "_summary", "status": "up=1/down=0", "checked": 1}) + "\n"
    )


class GuardWatchdogTests(unittest.TestCase):
    def run_gw(self, files: dict[str, str], extra_args=None, kick_map=None):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            bin_dir = t / "bin"
            bin_dir.mkdir()
            lc = bin_dir / "fake-launchctl"
            lc.write_text(FAKE_LAUNCHCTL)
            lc.chmod(0o755)
            sl = bin_dir / "sleep"
            sl.write_text(FAKE_SLEEP)
            sl.chmod(0o755)

            fmap = {}
            for name, content in files.items():
                fp = t / f"{name}.jsonl"
                fp.write_text(content)
                fmap[name] = str(fp)
            # map all home-relative default paths by overriding HOME to temp HOME with matching subpaths
            home = t / "home"
            for rel in [
                ".local/state/fleet-ops/net-heal.jsonl",
                ".local/state/fleet-ops/task-audit.jsonl",
                ".local/state/fleet-ops/tailscale-guard.jsonl",
                ".local/state/fleet-ops/backup-verify.jsonl",
                ".local/state/fleet-ops/offsite-verify.jsonl",
                ".local/state/grafana-backup/backup.jsonl",
            ]:
                p = home / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                key = rel.split("/")[-1].replace(".jsonl", "")
                content = files.get(key, healthy_round())
                p.write_text(content)
            lc_calls = t / "lc_calls.jsonl"
            km = t / "kick_map.json"
            km.write_text(json.dumps(kick_map or {
                "com.local.fleet-tailscale-guard": str(home / ".local/state/fleet-ops/tailscale-guard.jsonl"),
            }))
            env = dict(os.environ)
            env.update({
                "HOME": str(home),
                "PATH": f"{bin_dir}:{env['PATH']}",
                "GW_LAUNCHCTL_BIN": str(lc),
                "GW_LOG": str(t / "gw.jsonl"),
                "GW_STATE": str(t / "gw.state"),
                "FAKE_LC_CALLS": str(lc_calls),
                "FAKE_KICK_MAP": str(km),
            })
            r = subprocess.run(["/bin/bash", str(SCRIPT)] + (extra_args or []),
                               env=env, capture_output=True, text=True, timeout=20)
            self.assertEqual(r.returncode, 0, msg=r.stderr)
            logs = [json.loads(l) for l in (t / "gw.jsonl").read_text().splitlines()]
            calls = [json.loads(l) for l in lc_calls.read_text().splitlines()] if lc_calls.exists() else []
            return logs, calls

    def test_all_healthy_ok_and_no_kickstart(self):
        logs, calls = self.run_gw({})
        statuses = {l.get("node"): l.get("status") for l in logs if l.get("node")}
        self.assertEqual(statuses.get("net-heal"), "ok", msg=str(logs))
        self.assertEqual(statuses.get("ts-guard"), "ok")
        self.assertEqual(statuses.get("backup-verify"), "ok")
        self.assertEqual(statuses.get("offsite-verify"), "ok")
        self.assertFalse(any(a[0] == "kickstart" for a in calls), msg=str(calls))
        summary = [l for l in logs if l.get("node") == "_summary"][0]
        self.assertEqual(summary["checked"], 8)

    def test_discover_empty_round_is_detected_and_recovers(self):
        ts = iso_now()
        empty_round = (
            json.dumps({"ts": ts, "node": "_guard", "status": "discover_empty", "action": "skip_round"}) + "\n"
        )
        logs, calls = self.run_gw({"tailscale-guard": empty_round})
        tg = [l for l in logs if l.get("node") == "ts-guard"][0]
        self.assertEqual(tg["status"], "recovered", msg=str(tg))
        self.assertTrue(any(a[0] == "kickstart" and "com.local.fleet-tailscale-guard" in a[-1] for a in calls))

    def test_dry_run_stale_backup_verify_would_recover_without_kickstart(self):
        stale = json.dumps({"ts": iso_now(-50 * 3600), "item": "summary", "status": "ok"}) + "\n"
        logs, calls = self.run_gw({"backup-verify": stale}, extra_args=["--dry-run"])
        bv = [l for l in logs if l.get("node") == "backup-verify"][0]
        self.assertEqual(bv["status"], "would_recover", msg=str(bv))
        self.assertTrue(bv.get("dry_run"))
        self.assertFalse(any(a[0] == "kickstart" for a in calls), msg=str(calls))


if __name__ == "__main__":
    unittest.main()
