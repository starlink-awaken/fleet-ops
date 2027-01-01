"""tools/sync-standby-uptime-cache.sh 单文件同步契约测试（2026-12-31）。"""
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tools" / "sync-standby-uptime-cache.sh"


class SyncStandbyUptimeCacheTests(unittest.TestCase):
    def _run(self, with_source=True, rsync_rc=0):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            src = t / "standby-uptime.jsonl"
            if with_source:
                src.write_text('{"ok": true, "day": "2026-12-31"}\n', encoding="utf-8")
            fake_rsync = t / "fake-rsync.sh"
            args_log = t / "rsync-args.txt"
            fake_rsync.write_text(
                "#!/bin/sh\nprintf '%s\\n' \"$*\" > '" + str(args_log) + "'\nexit " + str(rsync_rc) + "\n",
                encoding="utf-8",
            )
            fake_rsync.chmod(0o755)
            env = dict(os.environ,
                       STANDBY_SYNC_SRC=str(src),
                       STANDBY_SYNC_RSYNC_BIN=str(fake_rsync))
            r = subprocess.run(["/bin/sh", str(SCRIPT)], env=env, capture_output=True, text=True,
                               timeout=15, stdin=subprocess.DEVNULL)
            logged = args_log.read_text(encoding="utf-8").strip() if args_log.exists() else None
            return r.returncode, logged

    def test_syntax_and_nonexec_mode_is_fine_via_sh(self):
        r = subprocess.run(["/bin/sh", "-n", str(SCRIPT)], capture_output=True, text=True,
                           timeout=10, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_pushes_to_ops_unit_ops_01_via_rsync_atomic_single_file(self):
        rc, logged = self._run(with_source=True)
        self.assertEqual(rc, 0)
        self.assertIsNotNone(logged)
        self.assertIn("-az", logged)
        self.assertIn("-- ", logged)
        self.assertTrue(logged.endswith("ops@100.111.221.105:/home/ops/.local/state/fleet-ops/"), logged)
        self.assertIn("BatchMode=yes", logged)

    def test_missing_source_skips_without_calling_rsync(self):
        rc, logged = self._run(with_source=False)
        self.assertEqual(rc, 0)
        self.assertIsNone(logged)


if __name__ == "__main__":
    unittest.main()
