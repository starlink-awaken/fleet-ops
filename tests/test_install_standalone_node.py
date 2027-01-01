"""独立 node 运行时安装器的契约测试（2026-12-23）。

背景（实测，非推断）: code-server 的 node 依赖要**迁出 Homebrew Cellar** ——
软链指向 /opt/homebrew/opt/node@22/bin/node 时，其**物理路径**仍在 Cellar/node@22/<版本> 内 ⇒
`brew uninstall node@22` 即断依赖；`brew reinstall code-server` 更是直接抹掉软链本身。

⇒ tools/install_standalone_node.sh 从 nodejs.org **官方发行包**取 node（校验 sha256），
   只把 bin/node 一个二进制落到 ~/.local/share/fleet-ops/runtime/node/ ⇒ 与 Homebrew 解耦。

契约（9 条）:
  ① --check 在未安装时 exit 1 且报 state=missing（只读，不建目录）
  ② --apply 用本地 tarball 安装成功 ⇒ state=ok；随后 --check exit 0；
     且安装物**物理路径不在 Cellar 内**（这条就是「迁出 Cellar」的判定）
  ③ tarball sha256 不符 ⇒ exit 4 且**不落盘**（不留半成品）
  ④ 解出的二进制自报版本不符 ⇒ exit 6 且不落盘
  ⑤ 幂等：第二次 --apply **零写入**（inode 与 mtime 不变）
  ⑥ 安装物落在 Cellar 内（模拟）⇒ --check 报 state=cellared 且 exit 1
  ⑦ --apply 缺 tarball ⇒ 失败且不落盘（不许静默成功）
  ⑧ --from-local 克隆本机 node ⇒ 成功、物理路径不在 Cellar 内、META 记录来源
  ⑨ --from-local 源版本不符 ⇒ exit 6 且不落盘

用例 hermetic: 自造 tarball + 临时目录 + 显式 env 覆盖 ⇒ 不碰网络、不碰真实机器。
"""

import hashlib
import os
import platform
import subprocess
import tarfile
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "tools" / "install_standalone_node.sh"
VERSION = "22.23.4"


def _arch() -> str:
    m = platform.machine()
    if m in ("arm64", "aarch64"):
        return "arm64"
    if m == "x86_64":
        return "x64"
    raise unittest.SkipTest(f"unsupported arch: {m}")


class InstallStandaloneNodeTest(unittest.TestCase):
    """安装器的行为契约。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fo-standalonenode-"))
        self.arch = _arch()
        self.runtime = self.tmp / "runtime"
        self.node = self.runtime / "bin" / "node"

    def tearDown(self):
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_tarball(self, version=VERSION, reported_version=None):
        """造一个形如官方包的 tarball: node-v<ver>-darwin-<arch>/bin/node。"""
        root = f"node-v{version}-darwin-{self.arch}"
        pkg = self.tmp / "pkg" / root / "bin"
        pkg.mkdir(parents=True, exist_ok=True)
        reported = reported_version or version
        node = pkg / "node"
        node.write_text(
            "#!/bin/sh\n"
            f'if [ "$1" = "--version" ]; then echo "v{reported}"; fi\n',
            encoding="utf-8",
        )
        node.chmod(0o755)
        tgz = self.tmp / f"{root}.tar.gz"
        with tarfile.open(tgz, "w:gz") as tf:
            tf.add(node, arcname=f"{root}/bin/node")
        digest = hashlib.sha256(tgz.read_bytes()).hexdigest()
        return tgz, digest

    def _run(self, mode, tarball=None, sha=None, extra=None):
        env = dict(os.environ)
        env.update({"FLEETOPS_RUNTIME_NODE_DIR": str(self.runtime)})
        if tarball is not None:
            env["FLEETOPS_NODE_TARBALL"] = str(tarball)
        if sha is not None:
            env["FLEETOPS_NODE_SHA256"] = sha
        if extra:
            env.update(extra)
        return subprocess.run(
            ["/bin/sh", str(SCRIPT), mode],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=120,
            stdin=subprocess.DEVNULL,
        )

    def test_check_reports_missing_without_creating_anything(self):
        """① 未安装 ⇒ --check exit 1 + state=missing，且不建目录。"""
        proc = self._run("--check")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("state=missing", proc.stdout)
        self.assertFalse(self.runtime.exists(), "--check 不得创建安装目录")

    def test_apply_installs_and_passes_check(self):
        """② --apply 安装成功 ⇒ state=ok，物理路径不在 Cellar 内。"""
        tgz, digest = self._make_tarball()
        proc = self._run("--apply", tarball=tgz, sha=digest)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("state=ok", proc.stdout)
        self.assertTrue(self.node.is_file())
        self.assertTrue(os.access(self.node, os.X_OK))
        real = os.path.realpath(self.node)
        self.assertNotIn("/Cellar/", real, "独立运行时不得落在 Cellar 内")
        check = self._run("--check")
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        self.assertIn("state=ok", check.stdout)

    def test_sha_mismatch_is_rejected_and_nothing_installed(self):
        """③ sha256 不符 ⇒ exit 4，且不落盘。"""
        tgz, _digest = self._make_tarball()
        proc = self._run("--apply", tarball=tgz, sha="0" * 64)
        self.assertEqual(proc.returncode, 4, proc.stdout + proc.stderr)
        self.assertFalse(self.node.exists(), "校验失败不得留下安装物")

    def test_version_mismatch_is_rejected(self):
        """④ 解出的二进制自报版本不符 ⇒ exit 6，且不落盘。"""
        tgz, digest = self._make_tarball(reported_version="v18.0.0")
        proc = self._run("--apply", tarball=tgz, sha=digest)
        self.assertEqual(proc.returncode, 6, proc.stdout + proc.stderr)
        self.assertFalse(self.node.exists(), "版本不符不得留下安装物")

    def test_apply_is_idempotent(self):
        """⑤ 第二次 --apply 零写入。"""
        tgz, digest = self._make_tarball()
        self._run("--apply", tarball=tgz, sha=digest)
        before = self.node.stat()
        proc = self._run("--apply", tarball=tgz, sha=digest)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        after = self.node.stat()
        self.assertEqual(before.st_ino, after.st_ino)
        self.assertEqual(before.st_mtime_ns, after.st_mtime_ns)

    def test_cellared_install_is_flagged(self):
        """⑥ 安装物落在 Cellar 内 ⇒ --check 报 state=cellared 且 exit 1。"""
        cellar = self.tmp / "Cellar" / "node" / "22.23.4" / "bin"
        cellar.mkdir(parents=True)
        fake = cellar / "node"
        fake.write_text("#!/bin/sh\necho v22.23.4\n", encoding="utf-8")
        fake.chmod(0o755)
        self.runtime = self.tmp / "Cellar" / "node" / "22.23.4"
        proc = self._run("--check")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("state=cellared", proc.stdout)

    def test_clone_from_local_node(self):
        """⑧ --from-local 克隆本机 node ⇒ 成功且物理路径不在 Cellar 内。"""
        src = self.tmp / "src" / "node"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = "--version" ]; then echo "v22.23.4"; fi\n',
            encoding="utf-8",
        )
        src.chmod(0o755)
        proc = self._run("--apply", extra={"FLEETOPS_NODE_CLONE_FROM": str(src)})
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("state=ok", proc.stdout)
        self.assertTrue(self.node.is_file())
        self.assertTrue(os.access(self.node, os.X_OK))
        self.assertNotIn("/Cellar/", os.path.realpath(self.node))
        meta = (self.runtime / "INSTALL-META.txt").read_text(encoding="utf-8")
        self.assertIn("source=clone:", meta)

    def test_clone_from_local_rejects_version_mismatch(self):
        """⑨ --from-local 源版本不符 ⇒ exit 6 且不落盘。"""
        src = self.tmp / "src" / "node"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = "--version" ]; then echo "v18.0.0"; fi\n',
            encoding="utf-8",
        )
        src.chmod(0o755)
        proc = self._run("--apply", extra={"FLEETOPS_NODE_CLONE_FROM": str(src)})
        self.assertEqual(proc.returncode, 6, proc.stdout + proc.stderr)
        self.assertFalse(self.node.exists())

    def test_missing_tarball_fails_without_installing(self):
        """⑦ 缺 tarball ⇒ 失败且不落盘（不许静默成功）。"""
        proc = self._run("--apply", tarball=self.tmp / "does-not-exist.tar.gz")
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse(self.node.exists())


if __name__ == "__main__":
    unittest.main()
