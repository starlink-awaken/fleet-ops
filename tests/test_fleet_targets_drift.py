"""fleet-targets-drift.sh 对 LAN 优先采集目标与失效 IP 的判别契约测试。"""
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
SCRIPT = REPO / "tools" / "fleet-targets-drift.sh"


class TargetsDriftTests(unittest.TestCase):
    def _run_case(self, targets, ts_ips, lan_ip="192.168.77.26"):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = root / "home"
            repo = root / "repo"
            bindir = root / "bin"
            (home / "monitoring/prometheus-fleet/file_sd").mkdir(parents=True)
            (home / ".local/state/fleet-ops").mkdir(parents=True)
            (repo / "inventory").mkdir(parents=True)
            bindir.mkdir()
            (repo / "inventory/hosts.toml").write_text(
                f'[[host]]\nid = "bot-06"\naccess_name = "unit-bot-06"\nlan_ip = "{lan_ip}"\ntailnet_ip = "100.75.196.93"\n'
            )
            sd = [{"targets": [t], "labels": {"instance": "bot-06"}} for t in targets]
            (home / "monitoring/prometheus-fleet/file_sd/node-fleet.json").write_text(json.dumps(sd))
            ts_json = json.dumps({
                "Self": {"TailscaleIPs": ["100.68.80.44"], "DNSName": "mbp.example.ts.net."},
                "Peer": {f"n{i}": {"TailscaleIPs": [ip], "DNSName": f"node{i}.example.ts.net."} for i, ip in enumerate(ts_ips)},
            })
            fake_ts = bindir / "tailscale"
            fake_ts.write_text("#!/bin/sh\ncat <<'J'\n" + ts_json + "\nJ\n")
            fake_ts.chmod(0o755)
            env = dict(os.environ, HOME=str(home), FLEET_OPS_REPO=str(repo), PATH=str(bindir) + ":" + os.environ.get("PATH", "/usr/bin:/bin"))
            r = subprocess.run(["/bin/bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=20)
            self.assertEqual(r.returncode, 0, msg=r.stderr)
            lines = (home / ".local/state/fleet-ops/targets-drift.jsonl").read_text().strip().splitlines()
            return json.loads(lines[-1]), r.stdout

    def test_indented_toml_fields_are_parsed(self):
        ts = "2027-01-01T01:00:00Z"
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            repo = root / "repo"
            (repo / "inventory").mkdir(parents=True)
            (repo / "inventory/hosts.toml").write_text(
                '[[host]]\n  id = "hk-vm"\n  access_name = "cloud-vps-02"\n  lan_ip = "143.203.52.36"\n',
                encoding="utf-8",
            )
            home = root / "home"
            (home / "monitoring/prometheus-fleet/file_sd").mkdir(parents=True)
            sd = [{"targets": ["143.203.52.36:9100"], "labels": {"instance": "hk-vm"}}]
            (home / "monitoring/prometheus-fleet/file_sd/node-fleet.json").write_text(json.dumps(sd))
            fake_bin = root / "bin"
            fake_bin.mkdir()
            fake_ts = fake_bin / "tailscale"
            fake_ts.write_text("#!/bin/sh\ncat <<'J'\n{\"Self\":{\"TailscaleIPs\":[\"100.1.1.1\"]},\"Peer\":{}}\nJ\n")
            fake_ts.chmod(0o755)
            import subprocess, os
            env = dict(os.environ)
            env.update({"HOME": str(home), "PATH": f"{fake_bin}:{env['PATH']}", "FLEET_OPS_REPO": str(repo)})
            r = subprocess.run(["sh", str(Path(__file__).resolve().parent.parent / "tools/fleet-targets-drift.sh")],
                               env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("✅ file_sd 所有目标都在", r.stdout)
            rec = json.loads((home / ".local/state/fleet-ops/targets-drift.jsonl").read_text().splitlines()[-1])
            self.assertEqual(rec["removed_from_tailnet"], {})

    def test_declared_lan_ip_is_not_treated_as_removed(self):
        rec, out = self._run_case(["192.168.77.26:9100"], ["100.75.196.93"], lan_ip="192.168.77.26")
        self.assertEqual(rec["removed_from_tailnet"], {}, msg=out)
        self.assertEqual(rec["lan_preferred_count"], 1)

    def test_stale_unknown_ip_is_still_reported_removed(self):
        rec, out = self._run_case(["192.0.2.99:9100"], ["100.75.196.93"], lan_ip="192.168.77.26")
        self.assertEqual(rec["removed_from_tailnet"], {"192.0.2.99": "bot-06"})
        self.assertIn("（1）", out)


if __name__ == "__main__":
    unittest.main()
