"""code-server 启动器（独立 node 运行时）的契约测试（2026-12-23）。

背景（实测，非推断）: code-server 的 CLI 是 JS 文件，shebang 写死
#!/opt/homebrew/opt/node@22/bin/node ⇒ **运行中的服务**的解释器仍在 Homebrew Cellar 内
（brew uninstall node@22 即断依赖）⇒ 要真正「迁出 Cellar」，系统域 LaunchDaemon 的
ProgramArguments 必须改为经启动器调用（启动器用**非 Cellar** 的独立 node 跑 CLI）。

契约（4 条）:
  ① 独立 node 就位 ⇒ 启动器用**它**执行 CLI（CLI 路径作为第一个参数）
  ② 独立 node 缺失 ⇒ 退回直接执行 CLI（保证服务总能起来，不因迁移失败而挂）
  ③ 启动器把 HOME 设为指定家目录（launchd 环境下 ~ 必须可解析）
  ④ CLI 不存在 ⇒ exit 1（明确失败，不静默）

用例 hermetic: 假 CLI + 假 node + 临时目录 ⇒ 不碰真实机器、不启动真 code-server。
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
LAUNCHER = REPO / "hosts" / "unit-mac-02" / "launchd" / "code-server-launcher.sh"


class CodeServerLauncherTest(unittest.TestCase):
    """启动器的行为契约。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fo-launcher-"))
        self.record = self.tmp / "record.txt"
        self.home = self.tmp / "home"
        self.home.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def _fake_cli(self, name="cli"):
        p = self.tmp / name
        p.write_text(
            "#!/bin/sh\n"
            f'printf "%s\\n" "$@" > "{self.record}"\n'
            "exit 0\n",
            encoding="utf-8",
        )
        p.chmod(0o755)
        return p

    def _fake_node(self):
        """假 node：把「自己收到的参数」与 $HOME 记到文件里。"""
        p = self.tmp / "node"
        p.write_text(
            "#!/bin/sh\n"
            f'printf "%s\\n" "$@" > "{self.record}"\n'
            f'printf "HOME=%s\\n" "$HOME" >> "{self.record}"\n'
            "exit 0\n",
            encoding="utf-8",
        )
        p.chmod(0o755)
        return p

    def _run(self, runtime_node, cli):
        env = dict(os.environ)
        env.update({
            "FLEETOPS_HOME_DIR": str(self.home),
            "FLEETOPS_RUNTIME_NODE": str(runtime_node),
            "FLEETOPS_CODE_SERVER_BIN": str(cli),
        })
        return subprocess.run(
            ["/bin/sh", str(LAUNCHER)],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=60,
            stdin=subprocess.DEVNULL,
        )

    def test_uses_standalone_node_when_available(self):
        """① 独立 node 就位 ⇒ 用它执行 CLI。"""
        node = self._fake_node()
        cli = self._fake_cli()
        proc = self._run(node, cli)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        body = self.record.read_text(encoding="utf-8")
        self.assertIn(str(cli), body, "CLI 路径必须是独立 node 的第一个参数")

    def test_falls_back_to_cli_when_runtime_node_missing(self):
        """② 独立 node 缺失 ⇒ 退回直接执行 CLI（服务仍能起来）。"""
        cli = self._fake_cli()
        proc = self._run(self.tmp / "nope" / "node", cli)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(self.record.exists(), "兜底路径也必须执行到 CLI")

    def test_sets_home_to_configured_dir(self):
        """③ 启动器把 HOME 设为指定家目录。"""
        node = self._fake_node()
        cli = self._fake_cli()
        self._run(node, cli)
        body = self.record.read_text(encoding="utf-8")
        self.assertIn(f"HOME={self.home}", body)

    def test_missing_cli_fails_loudly(self):
        """④ CLI 不存在 ⇒ exit 1。"""
        node = self._fake_node()
        proc = self._run(node, self.tmp / "no-such-cli")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("ERROR", proc.stderr)


if __name__ == "__main__":
    unittest.main()
