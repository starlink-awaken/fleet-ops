"""pve-dumps 保留策略的回归测试。

口径（2026-12-22 §0.91）:
  ① 每个 vmid 分组计数（不按全局计数，避免某台机被误清光）；
  ② 保留最近 KEEP 份；
  ③ 最近 KEEP_DAYS 天内的备份**无论份数**都保留（用文件名里的备份时间判，
     不用 mtime —— pusher 是 `cat | ssh cat >` 流式落盘，NAS 端 mtime 全是推送时刻）；
  ④ 默认 dry-run，`--apply` 才真删；
  ⑤ 只碰 `vzdump-*` 命名，其它文件绝不删。
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
import time
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tools" / "pve-dumps-retention.sh"

TS_RE = re.compile(r"vzdump-(qemu|lxc)-(\d+)-(\d{4}_\d{2}_\d{2}-\d{2}_\d{2}_\d{2})\.(.+)")


def _run(dump_dir: Path, *args: str, keep: int = 10, keep_days: int = 14) -> subprocess.CompletedProcess:
    env = dict(os.environ, PVE_DUMPS_DIR=str(dump_dir), KEEP=str(keep), KEEP_DAYS=str(keep_days))
    return subprocess.run(
        ["bash", str(SCRIPT), *args], capture_output=True, text=True, env=env, timeout=120
    )


def _make(dump_dir: Path, kind: str, vmid: str, stamp: str) -> Path:
    path = dump_dir / f"vzdump-{kind}-{vmid}-{stamp}.vma.zst"
    path.write_text("x", encoding="utf-8")
    return path


class PveDumpsRetentionTests(unittest.TestCase):
    def test_script_exists_and_is_executable(self):
        self.assertTrue(SCRIPT.exists())
        self.assertTrue(os.access(SCRIPT, os.X_OK))

    def test_default_is_dry_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            dump = Path(tmp) / "dump"
            dump.mkdir()
            # KEEP=1 但造 2 份 ⇒ 有 1 份进入删除候选，dry-run 只打印不真删
            _make(dump, "qemu", "101", "2026_01_01-03_00_00")
            _make(dump, "qemu", "101", "2026_01_02-03_00_00")
            proc = _run(dump, keep=1, keep_days=0)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("DEL", proc.stdout)
            self.assertEqual(len(list(dump.iterdir())), 2, "dry-run 绝不删文件")

    def test_apply_removes_only_beyond_keep(self):
        with tempfile.TemporaryDirectory() as tmp:
            dump = Path(tmp) / "dump"
            dump.mkdir()
            for i in range(1, 6):
                _make(dump, "qemu", "101", f"2026_01_{i:02d}-03_00_00")
            proc = _run(dump, "--apply", keep=3, keep_days=0)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            left = sorted(p.name for p in dump.iterdir())
            self.assertEqual(len(left), 3, left)
            self.assertIn("vzdump-qemu-101-2026_01_05-03_00_00.vma.zst", left)
            self.assertIn("vzdump-qemu-101-2026_01_04-03_00_00.vma.zst", left)
            self.assertIn("vzdump-qemu-101-2026_01_03-03_00_00.vma.zst", left)

    def test_recent_backups_are_protected_even_beyond_keep(self):
        """KEEP 再小，KEEP_DAYS 内的备份也不删（用文件名日期，不是 mtime）。"""
        with tempfile.TemporaryDirectory() as tmp:
            dump = Path(tmp) / "dump"
            dump.mkdir()
            today = time.strftime("%Y_%m_%d")
            # 5 个「今天」的备份 + 1 个一年前的
            for i in range(5):
                _make(dump, "lxc", "110", f"{today}-03_00_0{i}")
            old = _make(dump, "lxc", "110", "2025_01_01-03_00_00")
            # 让旧文件的 mtime 也变新，证明判定看文件名不看 mtime
            old.touch()
            proc = _run(dump, "--apply", keep=1, keep_days=14)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            left = sorted(p.name for p in dump.iterdir())
            self.assertEqual(len(left), 5, left)
            self.assertFalse(old.exists(), "一年前的备份应被删")
            self.assertEqual(sum(1 for n in left if today in n), 5)

    def test_unrelated_files_are_never_touched(self):
        with tempfile.TemporaryDirectory() as tmp:
            dump = Path(tmp) / "dump"
            dump.mkdir()
            readme = dump / "README.txt"
            readme.write_text("keep", encoding="utf-8")
            for i in range(1, 5):
                _make(dump, "qemu", "101", f"2026_01_{i:02d}-03_00_00")
            _run(dump, "--apply", keep=1, keep_days=0)
            self.assertTrue(readme.exists(), "非 vzdump 命名文件绝不被删")

    def test_groups_counted_per_vmid(self):
        """两个 vmid 各自独立计数：A 有 1 份、B 有 5 份，KEEP=3 ⇒ 只删 B 的 2 份。"""
        with tempfile.TemporaryDirectory() as tmp:
            dump = Path(tmp) / "dump"
            dump.mkdir()
            _make(dump, "qemu", "101", "2026_01_01-03_00_00")
            for i in range(1, 6):
                _make(dump, "qemu", "102", f"2026_01_{i:02d}-03_00_00")
            proc = _run(dump, "--apply", keep=3, keep_days=0)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            left = sorted(p.name for p in dump.iterdir())
            self.assertEqual(len(left), 4, left)
            self.assertIn("vzdump-qemu-101-2026_01_01-03_00_00.vma.zst", left)
            self.assertEqual(sum(1 for n in left if "-102-" in n), 3)

    def test_missing_directory_exits_nonzero(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = _run(Path(tmp) / "nope")
            self.assertNotEqual(proc.returncode, 0)


if __name__ == "__main__":
    unittest.main()
