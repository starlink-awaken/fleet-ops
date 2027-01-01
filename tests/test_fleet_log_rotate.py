"""tools/fleet_log_rotate.py 原地日志轮转安全性契约测试。"""
from __future__ import annotations

import os
import sys
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

import fleet_log_rotate as flr  # noqa: E402


class FleetLogRotateTests(unittest.TestCase):
    def test_rotates_preserving_inode_and_tail_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "cycle.log"
            payload = (b"0123456789abcdef" * 100000)[:1500000]  # ~1.5MB
            p.write_bytes(payload)
            ino_before = p.stat().st_ino

            status, before, after = flr.rotate_file(p, max_bytes=1024 * 1024, keep_bytes=64 * 1024)
            self.assertEqual(status, "rotated")
            self.assertEqual(before, len(payload))
            self.assertLessEqual(after, 64 * 1024)
            self.assertEqual(p.stat().st_ino, ino_before, "原地轮转必须保持原 inode 不变")
            self.assertEqual(p.read_bytes(), payload[-after:], "主文件保留内容必须等于原日志末尾")
            snap = (Path(str(p) + ".1")).read_bytes()
            self.assertEqual(snap, payload[-64 * 1024:], ".1 快照必须保存尾部 keep_bytes")

            status2, _, _ = flr.rotate_file(p, max_bytes=1024 * 1024, keep_bytes=64 * 1024)
            self.assertEqual(status2, "skipped-small")

    def test_open_append_fd_continues_without_sparse_holes(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "live.out"
            p.write_bytes(b"x" * 2_000_000)
            fd = os.open(str(p), os.O_WRONLY | os.O_APPEND)
            try:
                st1, _, _ = flr.rotate_file(p, max_bytes=1024 * 1024, keep_bytes=100 * 1024)
                self.assertEqual(st1, "rotated")
                os.write(fd, b"AFTER_ROTATION_MARKER\n")
            finally:
                os.close(fd)
            data = p.read_bytes()
            self.assertTrue(data.endswith(b"AFTER_ROTATION_MARKER\n"))
            self.assertNotIn(b"\x00", data, "O_APPEND 追加在原地截断后不得产生 NUL 空洞")

    def test_dry_run_makes_no_changes(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "a.log"
            p.write_bytes(b"a" * 2_000_000)
            before = p.read_bytes()
            rc = flr.main(["--file", str(p), "--max-mb", "1", "--keep-mb", "0.1", "--dry-run"])
            self.assertEqual(rc, 0)
            self.assertEqual(p.read_bytes(), before)
            self.assertFalse(Path(str(p) + ".1").exists())

    def test_collect_targets_skips_backups_and_symlinks_and_accepts_extra_files(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "logs"
            other = Path(td) / "other"
            d.mkdir()
            other.mkdir()
            f1 = d / "cycle.log"
            f1.write_bytes(b"1")
            (d / "cycle.log.1").write_bytes(b"old")
            (d / "daemon-error.log.gz").write_bytes(b"gz")
            link = d / "link.log"
            link.symlink_to(f1)
            ext = other / "daemon-error.log"
            ext.write_bytes(b"2")

            targets = flr.collect_targets([str(d)], [str(ext), str(d / "missing.log")])
            self.assertEqual(set(targets), {f1, ext})

    def test_invalid_threshold_args_rejected(self):
        rc = flr.main(["--dir", "/tmp", "--max-mb", "5", "--keep-mb", "10"])
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
