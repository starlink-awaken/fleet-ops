"""部署备份保留策略的契约(2026-12-06 真机暴露的遗留问题)。

背景:
  `scripts/sync_omlx_volume.sh` 每次部署都先 `cp -p <目标> <目标>.bak-<时间戳>` 做回滚点,
  但**从不清理** ⇒ 2026-12-06 实测 unit-mac-04 卷上 /Volumes/Model/omlx/bin/ 堆了
  **140 个 .bak-* 文件**(每次部署 7 个目标 × 多轮调试), 同一目录里还混着
  `.bak-buildcmd-` / `.bak-cli-` 这类别的旧备份 ⇒ 目录清单被噪音淹没, 人工排查要先过滤。

  处置: 清理逻辑收敛到**唯一实现** `scripts/prune_omlx_backups.sh`,
  部署脚本只负责"下发 + 调用"(不复制第二份实现 ⇒ 不漂移)。

本测试锁住三条不可退让的语义:
  ① 只删本脚本这套命名造出来的备份(<basename>.bak-YYYYMMDD-HHMMSS) ⇒ 手写的 .bak 不受伤。
  ② 按文件名里的时间戳排序留最近 N 份 ⇒ 与备份产生顺序一致, 不受 cp -p 的 mtime 影响。
  ③ 按 basename 精确隔离 ⇒ 清理 omlx 不会连带删掉 omlx-guard 的备份。
"""
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parent.parent
PRUNE = REPO / "scripts" / "prune_omlx_backups.sh"
SYNC = REPO / "scripts" / "sync_omlx_volume.sh"

STAMP = "20261206-120000"
# 备份名的精确形状: <basename>.bak-8 位日期-6 位时间
_BACKUP_RE = re.compile(r"^omlx\.bak-\d{8}-\d{6}$")


def _is_backup(name: str) -> bool:
    return bool(_BACKUP_RE.match(name))


def _stamp(n: int) -> str:
    """造出递增的时间戳名(位数固定 ⇒ 字典序 = 时间序)。"""
    return f"2026120{6 - n}-120000"


class PruneOmxlBackupsTests(unittest.TestCase):
    def _run(self, *args: str) -> subprocess.CompletedProcess:
        proc = subprocess.run(
            ["bash", str(PRUNE), *args], capture_output=True, text=True, timeout=60
        )
        self.assertEqual(
            proc.returncode, 0, f"prune failed: {proc.stdout}\n{proc.stderr}"
        )
        return proc

    def test_script_syntax_ok(self) -> None:
        self.assertTrue(PRUNE.is_file(), f"missing script: {PRUNE}")
        proc = subprocess.run(["bash", "-n", str(PRUNE)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

    def test_keeps_newest_n_and_never_touches_the_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            target = pathlib.Path(tmpdir) / "omlx"
            target.write_text("live\n")
            stamps = [_stamp(i) for i in range(6)]  # 6 份, 越靠前越新
            for s in stamps:
                (pathlib.Path(tmpdir) / f"omlx.bak-{s}").write_text("old\n")

            self._run("--keep", "3", "--target", str(target))

            left = sorted(p.name for p in pathlib.Path(tmpdir).glob("omlx.bak-*"))
            self.assertEqual(len(left), 3, f"应留 3 份, 实得 {left}")
            # 留的是**最新**的三份
            for s in stamps[:3]:
                self.assertIn(f"omlx.bak-{s}", left)
            for s in stamps[3:]:
                self.assertNotIn(f"omlx.bak-{s}", left)
            # 目标本身绝不能被删
            self.assertTrue(target.is_file())
            self.assertEqual(target.read_text(), "live\n")

    def test_keeps_zero_removes_all_matching_backups(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            target = pathlib.Path(tmpdir) / "omlx"
            target.write_text("live\n")
            for i in range(4):
                (pathlib.Path(tmpdir) / f"omlx.bak-{_stamp(i)}").write_text("old\n")

            self._run("--keep", "0", "--target", str(target))

            self.assertEqual(list(pathlib.Path(tmpdir).glob("omlx.bak-*")), [])
            self.assertTrue(target.is_file())

    def test_foreign_backup_names_survive(self) -> None:
        """只有本脚本这套命名才算备份 ⇒ 别的 .bak-* 一律不动。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            target = pathlib.Path(tmpdir) / "omlx"
            target.write_text("live\n")
            decoys = [
                "omlx.bak-buildcmd-20261206-0652",   # 别的后缀 ⇒ 不是本脚本造的
                "omlx.bak-cli-20260710-094915",
                "omlx.bak",                          # 没有时间戳
                "omlx.bak-2026",                     # 时间戳不完整
                "omlx.backup-20261206-120000",       # 前缀不同
                "omlx.bak-20261206-120000x",         # 尾部多一个字符
            ]
            for d in decoys:
                (pathlib.Path(tmpdir) / d).write_text("decoy\n")
            for i in range(5):
                (pathlib.Path(tmpdir) / f"omlx.bak-{_stamp(i)}").write_text("old\n")

            self._run("--keep", "1", "--target", str(target))

            for d in decoys:
                self.assertTrue(
                    (pathlib.Path(tmpdir) / d).is_file(), f"误删了不该删的: {d}"
                )
            # 只数**精确形状**的备份(8 位日期 + 6 位时间)⇒ 恰好留 1 份最新的
            kept = [p for p in pathlib.Path(tmpdir).glob("omlx.bak-*") if _is_backup(p.name)]
            self.assertEqual(len(kept), 1, f"应留 1 份, 实得 {[p.name for p in kept]}")
            self.assertEqual(kept[0].name, f"omlx.bak-{_stamp(0)}")

    def test_basename_isolation(self) -> None:
        """清理 omlx 不能连带删掉同目录里 omlx-guard 的备份。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            a = pathlib.Path(tmpdir) / "omlx"
            b = pathlib.Path(tmpdir) / "omlx-guard"
            a.write_text("a\n")
            b.write_text("b\n")
            for i in range(4):
                (pathlib.Path(tmpdir) / f"omlx.bak-{_stamp(i)}").write_text("old\n")
                (pathlib.Path(tmpdir) / f"omlx-guard.bak-{_stamp(i)}").write_text("old\n")

            self._run("--keep", "1", "--target", str(a))

            self.assertEqual(len(list(pathlib.Path(tmpdir).glob("omlx.bak-2*"))), 1)
            self.assertEqual(len(list(pathlib.Path(tmpdir).glob("omlx-guard.bak-2*"))), 4)
            self.assertTrue(b.is_file())

    def test_count_mode_does_not_delete(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            target = pathlib.Path(tmpdir) / "omlx"
            target.write_text("live\n")
            for i in range(3):
                (pathlib.Path(tmpdir) / f"omlx.bak-{_stamp(i)}").write_text("old\n")

            proc = self._run("--count", "--target", str(target))

            self.assertIn("3", proc.stdout)
            self.assertEqual(len(list(pathlib.Path(tmpdir).glob("omlx.bak-2*"))), 3)

    def test_invalid_arguments_rejected(self) -> None:
        proc = subprocess.run(
            ["bash", str(PRUNE), "--keep", "abc", "--target", "/tmp/x"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 2)
        proc = subprocess.run(
            ["bash", str(PRUNE), "--keep", "3"], capture_output=True, text=True, timeout=30
        )
        self.assertEqual(proc.returncode, 2)


class SyncWiringTests(unittest.TestCase):
    """部署脚本必须"下发 + 调用"那唯一一份实现, 且支持 --keep-backups。"""

    def test_sync_calls_the_single_prune_implementation(self) -> None:
        text = SYNC.read_text()
        self.assertIn("scripts/prune_omlx_backups.sh", text)
        self.assertIn("--keep-backups", text)
        self.assertIn("KEEP_BACKUPS", text)
        # 不许出现第二份就地实现(复制粘贴的清理逻辑 ⇒ 两处会漂移)
        self.assertNotIn("find .* -name '*.bak-*' -delete", text)

    def test_sync_script_syntax_ok(self) -> None:
        proc = subprocess.run(["bash", "-n", str(SYNC)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)


if __name__ == "__main__":
    unittest.main()
