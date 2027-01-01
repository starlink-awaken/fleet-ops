"""watchdog-ops-hub.sh 在 cron 极简 PATH 下的 lsof 解析与幂等行为契约（2026-12-31）。"""
import json
import subprocess
import tempfile
import time
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tools" / "watchdog-ops-hub.sh"


class WatchdogOpsHubTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)
        (self.d / "repo" / "hawkui").mkdir(parents=True)
        self.state = self.d / "state"
        self.state.mkdir()
        (self.state / "state.json").write_text(json.dumps({"ts": time.time()}), encoding="utf-8")

    def _env(self, extra=None):
        env = {
            "PATH": "/usr/bin:/bin",  # 复刻 macOS cron 极简 PATH（不含 /usr/sbin）
            "HOME": str(self.d / "home"),
            "FLEET_REPO": str(self.d / "repo"),
            "FLEET_OPS_STATE": str(self.state),
            "FLEET_OPS_ME_HOST": "unit-mac-03",
        }
        env.update(extra or {})
        return env

    def _log_text(self):
        p = self.state / "watchdog" / "watchdog.log"
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def test_minimal_path_with_lsof_visible_produces_no_false_fallback_notes(self):
        bin_dir = self.d / "fakebin"
        bin_dir.mkdir()
        fake_lsof = bin_dir / "lsof"
        fake_lsof.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        fake_lsof.chmod(0o755)
        r = subprocess.run(["/bin/sh", str(SCRIPT)],
                           env=self._env({"FLEET_OPS_EXTRA_PATH": str(bin_dir)}),
                           capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stderr)
        log = self._log_text()
        self.assertNotIn("lsof 不可见", log)
        self.assertNotIn("[restart]", log)

    def test_exported_path_header_resolves_real_lsof_under_cron_minimal_path(self):
        body = SCRIPT.read_text(encoding="utf-8")
        lines = body.splitlines()
        path_lines = [l for l in lines[:25] if l.startswith("PATH=") or l == "export PATH"]
        self.assertTrue(any("export PATH" == l.strip() for l in path_lines))
        script = "\n".join(path_lines) + "\ncommand -v lsof; lsof -nP -iTCP:1 -sTCP:LISTEN >/dev/null 2>&1; rc=$?; echo rc=$rc; [ \"$rc\" -ne 127 ]\n"
        r = subprocess.run(["/bin/sh", "-c", script], env={"PATH": "/usr/bin:/bin"},
                           capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, f"stdout={r.stdout} stderr={r.stderr}")
        self.assertTrue(r.stdout.splitlines()[0].endswith("/lsof"), r.stdout)
        self.assertNotIn("rc=127", r.stdout)

    def test_path_exports_usr_sbin_before_ensure_calls_and_uses_literal_lsof(self):
        body = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("/usr/sbin:/usr/bin:/sbin:/bin", body)
        self.assertIn("if lsof ", body)
        self.assertLess(body.index("export PATH"), body.index("ensure hawkui"))

    def test_non_hub_host_exits_zero_without_side_effects(self):
        r = subprocess.run(["/bin/sh", str(SCRIPT)], env=self._env({"FLEET_OPS_ME_HOST": "not-hub"}),
                           capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(self._log_text(), "")


    def test_prom_forward_uses_loopback_and_existing_ssh_key(self):
        body = SCRIPT.read_text(encoding="utf-8")
        self.assertIn('ensure prom-forward 19091', body)
        self.assertIn('127.0.0.1:19091:127.0.0.1:9091', body)
        self.assertIn('GatewayPorts=no', body)
        self.assertIn('id_ed25519', body)

if __name__ == "__main__":
    unittest.main()
