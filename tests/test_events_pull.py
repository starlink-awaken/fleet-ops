"""events.pull 在远端 jobs.jsonl 被 copytruncate 后的偏移重置契约（2026-12-31）。"""
import json
import subprocess
import sys
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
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


    def test_caught_up_at_eof_does_not_reread_or_rewind(self):
        # 已追平：prev_consumed == sz == 120，start 为 121，远端应返回 st=121 与空体，不重读
        (self.d / "jobs-offsets.json").write_text(json.dumps({"studio-01": 120}))
        with mock.patch.object(events, "_file", side_effect=lambda name="jobs.jsonl": self.d / name), \
             mock.patch.object(events.subprocess, "run",
                               return_value=subprocess.CompletedProcess([], 0, stdout=b"FLEET_META 120 121\n", stderr=b"")) as sp:
            got = events.pull(["studio-01"], {})
        offs = json.loads((self.d / "jobs-offsets.json").read_text())
        self.assertEqual(got["studio-01"], 0)
        self.assertEqual(offs["studio-01"], 120)
        self.assertIn("-lt 120", sp.call_args.args[0][-1])
        self.assertFalse((self.d / "jobs-all.jsonl").exists() and (self.d / "jobs-all.jsonl").stat().st_size > 0)

    def test_real_local_shell_snippet_caught_up_and_shrunk(self):
        import os
        fdir = self.d / "home/.local/state/fleet-ops"
        fdir.mkdir(parents=True)
        target = fdir / "jobs.jsonl"
        body = b'{"job":"x","status":"ok"}\n' * 20
        target.write_bytes(body)
        env = dict(os.environ, HOME=str(self.d / "home"))

        def run_remote(prev):
            start = prev + 1
            cmd = (
                'f=~/.local/state/fleet-ops/jobs.jsonl; if [ -f "$f" ]; then '
                'sz=$(wc -c < "$f" | tr -d " "); '
                f'st={start}; if [ "$sz" -lt {prev} ]; then st=1; fi; '
                'printf "FLEET_META %s %s\\n" "$sz" "$st"; '
                'tail -c +"$st" "$f"; fi'
            )
            return subprocess.run(["/bin/sh", "-c", cmd], capture_output=True, env=env, timeout=10).stdout

        out_caught = run_remote(len(body))
        self.assertEqual(out_caught, f"FLEET_META {len(body)} {len(body)+1}\n".encode())
        # 远端收缩到 30 字节（小于 prev=len(body)）⇒ 从头读新内容
        target.write_bytes(body[:30])
        out_shrunk = run_remote(len(body))
        self.assertEqual(out_shrunk, b"FLEET_META 30 1\n" + body[:30])


if __name__ == "__main__":
    unittest.main()
