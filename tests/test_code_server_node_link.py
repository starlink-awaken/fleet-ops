"""code-server node 软链自愈守卫的契约测试（2026-12-23）。

背景（实测，非推断）: brew 打包的 code-server **缺** libexec/lib/vscode/node，
而 libexec/lib/vscode/bin/code-server-oss 写死 "$ROOT/node" ⇒ 该脚本缺 node 就不可执行;
手工补的软链住在 **Cellar 内** ⇒ brew reinstall / upgrade 重建版本目录 ⇒ 软链必丢。

⇒ tools/ensure_code_server_node_link.sh 把「补软链」做成幂等、可自愈的动作。
本测试用**临时目录假前缀**跑真脚本 ⇒ 不碰任何真实机器、不依赖 brew。

契约（11 条）:
  ① 软链缺失 ⇒ --check 只读报 needs-repair 且 exit 1（**不写任何东西**）
  ② --apply 幂等修复 ⇒ 软链建成、指向目标 node、--check 随后 exit 0
  ③ 已健康 ⇒ --apply **零写入**（inode/mtime 不变）
  ④ 软链指向失效（目标已被删）⇒ --apply 能修复
  ⑤ 路径存在但**不是软链** ⇒ 一律不覆盖（发行版自己提供的实体文件不碰）
  ⑥ 前缀不存在（未安装）⇒ 跳过并 exit 0（定时作业不该因为没装而报错）
  ⑦ --apply 连跑两次 ⇒ 第二次无写入
  ⑧ **迁移判定**：软链健康但目标**在 Cellar 内** ⇒ --check 报 needs-migration exit 1，
     --apply 报 migrated 并改指**非 Cellar** 的 node（这就是「迁出 Cellar」的守卫语义）
  ⑨ 目标在 Cellar 内且**无可用替代** ⇒ 报 state=cellared（明确标记，不装作健康）
  ⑩ 显式覆盖（FLEETOPS_NODE_BIN）**优先于**独立运行时目录（原样尊重）
  ⑪ 独立运行时目录里的 node **优先于** CLI shebang（即使 shebang 指向 Cellar 内）
"""

import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "tools" / "ensure_code_server_node_link.sh"


class EnsureCodeServerNodeLinkTest(unittest.TestCase):
    """守卫脚本的行为契约。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fo-nodelink-"))
        self.prefix = self.tmp / "prefix"
        self.vscode = self.prefix / "libexec" / "lib" / "vscode"
        self.vscode.mkdir(parents=True)
        self.link = self.vscode / "node"
        self.nodebin = self.tmp / "nodebin" / "node"
        self.nodebin.parent.mkdir(parents=True)
        self.nodebin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.nodebin.chmod(0o755)
        self.log = self.tmp / "guard.log"

    def tearDown(self):
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, mode, use_node_bin=True, extra=None):
        env = dict(os.environ)
        env.update({
            "FLEETOPS_CS_PREFIX": str(self.prefix),
            "FLEETOPS_CS_LOG": str(self.log),
        })
        if use_node_bin:
            env["FLEETOPS_NODE_BIN"] = str(self.nodebin)
        else:
            env.pop("FLEETOPS_NODE_BIN", None)
        if extra:
            env.update(extra)
        proc = subprocess.run(
            ["/bin/sh", str(SCRIPT), mode],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=60,
        )
        return proc

    def _make_node(self, path):
        """造一个可执行的假 node 二进制。"""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        path.chmod(0o755)
        return path

    def _cellar_node(self):
        """造一个**物理路径在 Cellar 内**的假 node（迁移判定的关键构造）。"""
        return self._make_node(
            self.tmp / "Cellar" / "node@22" / "22.23.4_2" / "bin" / "node")

    def test_check_is_readonly_and_reports_need_repair(self):
        """① 软链缺失: --check exit 1 + 只读（不建任何东西）。"""
        proc = self._run("--check")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("state=needs-repair", proc.stdout)
        self.assertFalse(self.link.exists() and self.link.is_symlink())
        self.assertFalse(self.link.exists(), "--check 不得创建软链")

    def test_apply_creates_symlink_and_check_then_passes(self):
        """② --apply 建软链（指向目标 node），随后 --check exit 0。"""
        proc = self._run("--apply")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("state=repaired", proc.stdout)
        self.assertTrue(self.link.is_symlink())
        self.assertEqual(os.readlink(self.link), str(self.nodebin))
        self.assertTrue(os.access(self.link, os.X_OK), "软链必须可执行")
        again = self._run("--check")
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertIn("state=ok", again.stdout)

    def test_apply_is_noop_when_already_healthy(self):
        """③ 已健康 ⇒ --apply 零写入（inode 与 mtime 都不变）。"""
        self._run("--apply")
        before = self.link.lstat()
        proc = self._run("--apply")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("state=ok", proc.stdout)
        after = self.link.lstat()
        self.assertEqual(before.st_ino, after.st_ino, "健康态不得重建软链")
        self.assertEqual(before.st_mtime_ns, after.st_mtime_ns, "健康态不得改写软链")

    def test_apply_repairs_broken_symlink(self):
        """④ 软链指向已失效的目标 ⇒ --apply 能修复。"""
        self.link.symlink_to(self.tmp / "gone" / "node")
        check = self._run("--check")
        self.assertEqual(check.returncode, 1, check.stdout + check.stderr)
        proc = self._run("--apply")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("state=repaired", proc.stdout)
        self.assertEqual(os.readlink(self.link), str(self.nodebin))

    def test_regular_file_is_never_overwritten(self):
        """⑤ 路径存在但不是软链 ⇒ 不覆盖（发行版自己提供的文件不碰）。"""
        self.link.write_text("not-a-symlink", encoding="utf-8")
        proc = self._run("--apply")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("state=ok-not-symlink", proc.stdout)
        self.assertFalse(self.link.is_symlink())
        self.assertEqual(self.link.read_text(encoding="utf-8"), "not-a-symlink")

    def test_missing_prefix_is_skipped_not_failed(self):
        """⑥ 前缀不存在 ⇒ 跳过并 exit 0（定时作业不该因未安装而报错）。"""
        env_prefix = self.tmp / "not-installed"
        env = dict(os.environ)
        env.update({
            "FLEETOPS_CS_PREFIX": str(env_prefix),
            "FLEETOPS_NODE_BIN": str(self.nodebin),
            "FLEETOPS_CS_LOG": str(self.log),
        })
        proc = subprocess.run(
            ["/bin/sh", str(SCRIPT), "--apply"],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("SKIP", proc.stdout)

    def test_apply_twice_is_stable(self):
        """⑦ --apply 连跑两次 ⇒ 第二次零写入。"""
        self._run("--apply")
        first = self.link.lstat()
        self._run("--apply")
        second = self.link.lstat()
        self.assertEqual(first.st_ino, second.st_ino)
        self.assertEqual(first.st_mtime_ns, second.st_mtime_ns)


    def test_cellar_target_is_migrated_to_non_cellar_node(self):
        """⑧ 软链健康但目标在 Cellar 内 ⇒ 需迁移：--check exit 1，--apply 改指非 Cellar 节点。"""
        cellar_node = self._cellar_node()
        self.link.symlink_to(cellar_node)
        runtime = self.tmp / "runtime"
        runtime_node = self._make_node(runtime / "bin" / "node")
        extra = {"FLEETOPS_RUNTIME_NODE_DIR": str(runtime)}

        check = self._run("--check", use_node_bin=False, extra=extra)
        self.assertEqual(check.returncode, 1, check.stdout + check.stderr)
        self.assertIn("state=needs-migration", check.stdout)
        self.assertEqual(os.readlink(self.link), str(cellar_node),
                         "--check 不得改动软链")

        proc = self._run("--apply", use_node_bin=False, extra=extra)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("state=migrated", proc.stdout)
        self.assertEqual(os.readlink(self.link), str(runtime_node),
                         "迁移后必须指向非 Cellar 的 node")

    def test_cellar_target_without_alternative_is_flagged(self):
        """⑨ 目标在 Cellar 内且**无可用替代** ⇒ state=cellared（明确标记，不装作健康）。"""
        cellar_node = self._cellar_node()
        self.link.symlink_to(cellar_node)
        # PATH 只留系统目录 ⇒ 排除掉 /opt/homebrew/bin/node 这个 Cellar 内的候选
        extra = {"PATH": "/usr/bin:/bin", "FLEETOPS_NODE_BIN": str(cellar_node)}
        proc = self._run("--check", extra=extra)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("state=cellared", proc.stdout)

    def test_explicit_override_wins_over_runtime_dir(self):
        """⑩ 显式覆盖（FLEETOPS_NODE_BIN）优先于独立运行时目录（原样尊重）。"""
        runtime = self.tmp / "runtime"
        runtime_node = self._make_node(runtime / "bin" / "node")
        explicit = self._make_node(self.tmp / "explicit" / "node")
        extra = {"FLEETOPS_RUNTIME_NODE_DIR": str(runtime)}
        proc = self._run("--apply", extra=extra)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(os.readlink(self.link), str(self.nodebin),
                         "显式覆盖必须胜出")
        self.assertNotEqual(os.readlink(self.link), str(runtime_node))

    def test_runtime_dir_node_wins_over_cellar_shebang(self):
        """⑪ 独立运行时目录里的 node 优先于 CLI shebang（即使 shebang 在 Cellar 内）。"""
        cellar_node = self._cellar_node()
        fake_bin = self.tmp / "fakebin"
        fake_bin.mkdir(parents=True)
        cs = fake_bin / "code-server"
        cs.write_text(f"#!{cellar_node}\n", encoding="utf-8")
        cs.chmod(0o755)
        runtime = self.tmp / "runtime"
        runtime_node = self._make_node(runtime / "bin" / "node")
        extra = {
            "FLEETOPS_RUNTIME_NODE_DIR": str(runtime),
            "PATH": f"{fake_bin}:/usr/bin:/bin",
        }
        proc = self._run("--apply", use_node_bin=False, extra=extra)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(os.readlink(self.link), str(runtime_node),
                         "独立运行时必须胜过 Cellar 内的 shebang node")


if __name__ == "__main__":
    unittest.main()
