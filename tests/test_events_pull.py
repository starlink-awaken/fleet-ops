"""events.pull 在远端 jobs.jsonl 被 copytruncate 后的偏移重置契约（2026-12-31）。"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import events  # noqa: E402


def _line(obj) -> bytes:
    return (json.dumps(obj, ensure_ascii=False) + "\n").encode()


class PullOffsetTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.d = Path(self.tmpdir.name)

    def _run_pull(self, offsets: dict, remote_stdout: bytes):
        (self.d / "jobs-offsets.json").write_text(json.dumps(offsets))
        with mock.patch.object(events, "_file", side_effect=lambda name="jobs.jsonl": self.d / name), \
             mock.patch.object(events.subprocess, "run",
                               return_value=subprocess.CompletedProcess([], 0, stdout=remote_stdout, stderr=b"")) as sp:
            got = events.pull(["studio-01"], {"studio-01": "studio-01"})
        offs = json.loads((self.d / "jobs-offsets.json").read_text())
        out_path = self.d / "jobs-all.jsonl"
        out = [json.loads(l) for l in out_path.read_bytes().splitlines()] if out_path.exists() else []
        return got, offs, out, sp.call_args.args[0][-1]

    def test_normal_append_advances_from_previous_offset(self):
        body = _line({"job": "a", "status": "ok"}) + _line({"job": "b", "status": "ok"})
        got, offs, out, cmd = self._run_pull({"studio-01": 100}, f"FLEET_META {100+len(body)} 101\n".encode() + body)
        self.assertEqual(got["studio-01"], 2)
        self.assertEqual(offs["studio-01"], 100 + len(body))
        self.assertEqual(len(out), 2)
        self.assertIn("st=101;", cmd)

    def test_shrink_after_copytruncate_resets_offset_instead_of_sticking(self):
        # 旧偏移 5_000_000，远端文件被截断后只有 100 字节新内容
        body = _line({"job": "new1", "status": "ok"}) + _line({"job": "new2", "status": "fail"})
        self.assertGreater(len(body), 0)
        got, offs, out, _ = self._run_pull({"studio-01": 5_000_000}, f"FLEET_META {len(body)} 1\n".encode() + body)
        self.assertEqual(got["studio-01"], 2)
        self.assertEqual(offs["studio-01"], len(body))
        self.assertEqual([r["job"] for r in out], ["new1", "new2"])
        self.assertEqual(out[0]["host"], "studio-01")

    def test_truncate_to_zero_resets_offset_to_zero(self):
        got, offs, out, _ = self._run_pull({"studio-01": 5_000_000}, b"FLEET_META 0 1\n")
        self.assertEqual(got["studio-01"], 0)
        self.assertEqual(offs["studio-01"], 0)
        self.assertEqual(out, [])

    def test_partial_trailing_line_offset_only_advances_to_last_newline(self):
        good = _line({"job": "ok1", "status": "ok"})
        partial = b'{"job":"partial"'
        got, offs, out, _ = self._run_pull({"studio-01": 0}, f"FLEET_META {len(good)+len(partial)} 1\n".encode() + good + partial)
        self.assertEqual(got["studio-01"], 1)
        self.assertEqual(offs["studio-01"], len(good))
        self.assertEqual(len(out), 1)

    def test_ssh_failure_keeps_offset_unchanged(self):
        (self.d / "jobs-offsets.json").write_text(json.dumps({"studio-01": 777}))
        with mock.patch.object(events, "_file", side_effect=lambda name="jobs.jsonl": self.d / name), \
             mock.patch.object(events.subprocess, "run",
                               return_value=subprocess.CompletedProcess([], 255, stdout=b"", stderr=b"down")):
            got = events.pull(["studio-01"], {"studio-01": "studio-01"})
        offs = json.loads((self.d / "jobs-offsets.json").read_text())
        self.assertEqual(got["studio-01"], -1)
        self.assertEqual(offs["studio-01"], 777)


if __name__ == "__main__":
    unittest.main()
