"""fleet-change-log.sh 台账写入/读取对非 UTF-8 字节与 surrogateescape 参数的容错测试。"""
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
SCRIPT = REPO / "tools" / "fleet-change-log.sh"


class ChangeLogRobustnessTests(unittest.TestCase):
    def _run(self, home: Path, *args, raw_bytes_args=None):
        env = dict(os.environ)
        env["HOME"] = str(home)
        if raw_bytes_args is not None:
            import os as _os
            argv_b = [b"/bin/bash", os.fsencode(str(SCRIPT))] + [os.fsencode(a) if isinstance(a, str) else a for a in raw_bytes_args]
            return subprocess.run(argv_b, env=env, capture_output=True, timeout=20, stdin=subprocess.DEVNULL)
        return subprocess.run(
            ["bash", str(SCRIPT), *args],
            env=env, capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL,
        )

    def test_normal_chinese_record_and_list(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            r = self._run(home, "record", "registry", "update", "正常中文原因", "详情 abc")
            self.assertEqual(r.returncode, 0, r.stderr)
            ledger = home / ".local/state/fleet-ops/change-log.jsonl"
            rows = [json.loads(l) for l in ledger.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["reason"], "正常中文原因")
            rl = self._run(home, "list")
            self.assertEqual(rl.returncode, 0)
            self.assertIn("正常中文原因", rl.stdout)

    def test_raw_non_utf8_byte_in_detail_does_not_crash_ledger_write(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            r = self._run(home, raw_bytes_args=[
                b"record", b"registry", b"update", "raw byte test", b"bad-byte:\xff:\xfe end",
            ])
            self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", errors="replace"))
            ledger = home / ".local/state/fleet-ops/change-log.jsonl"
            lines = ledger.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 1)
            obj = json.loads(lines[0])
            self.assertEqual(obj["reason"], "raw byte test")
            self.assertIn("bad-byte:", obj["detail"])

    def test_corrupted_bytes_line_in_existing_ledger_does_not_break_list(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            self.assertEqual(self._run(home, "record", "registry", "update", "good row").returncode, 0)
            ledger = home / ".local/state/fleet-ops/change-log.jsonl"
            with open(ledger, "ab") as f:
                f.write(b'{"broken": "\xff\xfe not json"}\n')
            rl = self._run(home, "list")
            self.assertEqual(rl.returncode, 0, rl.stderr)
            self.assertIn("good row", rl.stdout)


if __name__ == "__main__":
    unittest.main()
