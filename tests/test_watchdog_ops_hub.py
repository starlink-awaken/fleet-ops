"""watchdog-ops-hub.sh 在 cron 极简 PATH 下的 lsof 解析与幂等行为契约（2026-12-31）。"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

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
            "PATH": "/usr/bin:/bin",  # 复刻 macOS cron 极简 PATH（不含 /usr/sbin 与 /opt/homebrew/bin）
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

    def test_minimal_path_with_listening_lsof_produces_no_false_fallback_notes(self):
        fake_lsof = self.d / "fake-lsof.sh"
        fake_lsof.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        fake_lsof.chmod(0o755)
        r = subprocess.run(["/bin/sh", str(SCRIPT)], env=self._env({"LSOF": str(fake_lsof)}),
                           capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stderr)
        log = self._log_text()
        self.assertNotIn("lsof 不可见", log)
        self.assertNotIn("[restart]", log)

    def test_real_usr_sbin_lsof_resolves_under_minimal_cron_path(self):
        if not os.path.exists("/usr/sbin/lsof"):
            self.skipTest("本机无 /usr/sbin/lsof（Linux CI 跳过实机路径断言）")
        r = subprocess.run(
            ["/bin/sh", "-c", 'PATH="/usr/bin:/bin"; PATH="/usr/sbin:/usr/bin:/sbin:/bin"; "$1" -nP -iTCP:1 -sTCP:LISTEN >/dev/null 2>&1; echo rc=$?', "sh", "/usr/sbin/lsof"],
            capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("rc=", r.stdout)
        self.assertNotIn("rc=127", r.stdout)

    def test_static_no_bare_lsof_invocations_and_path_has_usrsbin(self):
        body = SCRIPT.read_text(encoding="utf-8")
        for line in body.splitlines():
            s = line.strip()
            if s.startswith("#"):
                continue
            self.assertNotIn("if lsof ", s)
            self.assertNotIn("|| lsof ", s)
        self.assertIn('LSOF="${LSOF:-/usr/sbin/lsof}"', body)
        self.assertIn("/usr/sbin:/usr/bin:/sbin:/bin", body)

    def test_non_hub_host_exits_zero_without_side_effects(self):
        r = subprocess.run(["/bin/sh", str(SCRIPT)], env=self._env({"FLEET_OPS_ME_HOST": "not-hub"}),
                           capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(self._log_text(), "")


if __name__ == "__main__":
    unittest.main()
