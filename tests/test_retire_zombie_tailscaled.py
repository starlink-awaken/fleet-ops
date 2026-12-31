import os
import pathlib
import plistlib
import subprocess
import tempfile
import unittest

TOOLS = pathlib.Path(__file__).resolve().parent.parent / "tools"
SCRIPT = TOOLS / "retire-zombie-tailscaled.sh"


class RetireZombieTailscaledTests(unittest.TestCase):
    """退役僵尸 tailscaled launchd daemon 的脚本契约(2026-12-21, unit-mac-02 起因)。

    背景: unit-mac-02 上真正在服务 tailnet 的是 macOS 网络扩展; 旧的 launchd daemon
    处于 Logged out(无 node key), 只占一个陈旧 socket ⇒ 站点 CLI 读数全是误报。
    ⇒ 退役它必须**只碰 launchd daemon**, 绝不碰网络扩展 ⇒⇒ 前置条件不满足就拒绝执行。
    """

    def _fake(self, tmpdir: pathlib.Path, name: str, body: str) -> pathlib.Path:
        p = tmpdir / "bin" / name
        p.write_text(body, encoding="utf-8")
        p.chmod(0o755)
        return p

    def _env(self, tmpdir: pathlib.Path, uid: int = 501, se: bool = True, bootout_rc: int = 0) -> dict:
        bindir = tmpdir / "bin"
        bindir.mkdir(exist_ok=True)
        id_body = f"#!/bin/bash\nif [ \"$1\" = \"-u\" ]; then echo {uid}; else exec /usr/bin/id \"$@\"; fi\n"
        self._fake(tmpdir, "id", id_body)
        self._fake(tmpdir, "launchctl",
                   "#!/bin/bash\necho \"launchctl $*\" >> \"$TS_CALL_LOG\"\n"
                   "case \"$1\" in\n"
                   "  print) echo '    state = running'; echo '    active count = 1' ;;\n"
                   "  bootout) exit BOOTOUT_RC ;;\n"
                   "  disable) exit 0 ;;\n"
                   "  bootstrap) exit 0 ;;\n"
                   "esac\n".replace("BOOTOUT_RC", str(bootout_rc)))
        se_line = ("echo '*\\t*\\tW5364U7YZB\\tio.tailscale.ipn.macsys.network-extension "
                   "(1.104.5/101.104.5)\\tTailscale Network Extension\\t[activated enabled]'"
                   if se else "echo '(no extension)'")
        self._fake(tmpdir, "systemextensionsctl", "#!/bin/bash\n" + se_line + "\n")
        self._fake(tmpdir, "ifconfig",
                   "#!/bin/bash\n"
                   "echo 'utun3: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1380'\n"
                   "echo '\\tinet 100.124.50.75 netmask 0xff000000 scope 0x1'\n")
        self._fake(tmpdir, "ps",
                   "#!/bin/bash\necho '19702 root /opt/homebrew/opt/tailscale/bin/tailscaled'\n")
        plist = tmpdir / "sh.brew.tailscale.plist"
        plist.write_bytes(plistlib.dumps({"Label": "sh.brew.tailscale",
                                             "ProgramArguments": ["/opt/homebrew/opt/tailscale/bin/tailscaled"],
                                             "KeepAlive": True, "RunAtLoad": True}))
        env = os.environ.copy()
        env["PATH"] = str(bindir) + ":" + env.get("PATH", "")
        env["TS_LAUNCHD_PLIST"] = str(plist)
        env["TS_BACKUP_DIR"] = str(tmpdir / "backups")
        env["TS_CALL_LOG"] = str(tmpdir / "calls.log")
        env["TS_FAKE_UID"] = str(uid)
        return {"env": env, "plist": plist, "log": tmpdir / "calls.log",
                "backup_dir": tmpdir / "backups"}

    def _run(self, env, *args):
        # ⚠ 必须带 timeout + 断 stdin（台账 §0.53：子进程继承父 stdin 会永久挂死整轮单测）。
        # 2026-12-31 完整套件下两次 60s 偶发超时（单独重跑恒绿，30+ 次含满载复现均 <2.5s，
        # 仅出现在整套 2300 tests 的重负载轮次）。超时时转储脚本已产出的部分输出，
        # 把下一次复发变成可诊断工件（挂在哪一步）而不是裸异常。
        try:
            return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True,
                                  env=env, check=False, timeout=60, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired as exc:
            def _text(value):
                if isinstance(value, bytes):
                    return value.decode("utf-8", "replace")
                return value or ""
            raise AssertionError(
                f"retire-zombie-tailscaled 超时(60s), args={args}\n"
                f"--- 脚本部分 stdout ---\n{_text(exc.stdout)}\n"
                f"--- 脚本部分 stderr ---\n{_text(exc.stderr)}\n"
                "(用于定位挂死步骤; 单独重跑通过请把本段贴进台账)"
            ) from exc


    def test_dry_run_changes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = pathlib.Path(tmp)
            ctx = self._env(tmpdir)
            proc = self._run(ctx["env"])
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertTrue(ctx["plist"].is_file(), "dry-run 不得动 plist")
            calls = ctx["log"].read_text() if ctx["log"].is_file() else ""
            self.assertNotIn("bootout", calls)
            self.assertNotIn("disable", calls)
            self.assertEqual(list(tmpdir.glob("*.retired-*")), [])

    def test_apply_without_root_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = pathlib.Path(tmp)
            ctx = self._env(tmpdir, uid=501)
            proc = self._run(ctx["env"], "--apply")
            self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
            self.assertIn("root", proc.stdout + proc.stderr)
            self.assertTrue(ctx["plist"].is_file())
            calls = ctx["log"].read_text() if ctx["log"].is_file() else ""
            self.assertNotIn("bootout", calls)

    def test_apply_refuses_when_extension_missing(self) -> None:
        """网络扩展不在位 ⇒⇒ 拒绝退役(否则可能把真节点打死)。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = pathlib.Path(tmp)
            ctx = self._env(tmpdir, uid=0, se=False)
            proc = self._run(ctx["env"], "--apply")
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            self.assertIn("前置条件", proc.stdout + proc.stderr)
            self.assertTrue(ctx["plist"].is_file())
            calls = ctx["log"].read_text() if ctx["log"].is_file() else ""
            self.assertNotIn("bootout", calls)

    def test_apply_retires_daemon(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = pathlib.Path(tmp)
            ctx = self._env(tmpdir, uid=0)
            proc = self._run(ctx["env"], "--apply")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertFalse(ctx["plist"].is_file(), "plist 应当被移走")
            self.assertEqual(len(list(tmpdir.glob("*.retired-*"))), 1)
            self.assertTrue(list(ctx["backup_dir"].glob("*.bak-*")), "必须有备份")
            calls = ctx["log"].read_text()
            self.assertIn("bootout", calls)
            self.assertIn("disable", calls)

    def test_apply_aborts_when_bootout_fails(self) -> None:
        """bootout 失败 ⇒⇒ 中止且现场不变(plist 仍在)。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = pathlib.Path(tmp)
            ctx = self._env(tmpdir, uid=0, bootout_rc=1)
            proc = self._run(ctx["env"], "--apply")
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertTrue(ctx["plist"].is_file(), "bootout 失败时 plist 必须原样不动")

    def test_rollback_restores_plist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = pathlib.Path(tmp)
            ctx = self._env(tmpdir, uid=0)
            self.assertEqual(self._run(ctx["env"], "--apply").returncode, 0)
            bak = next(iter(ctx["backup_dir"].glob("*.bak-*")))
            proc = self._run(ctx["env"], "--rollback", str(bak))
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertTrue(ctx["plist"].is_file(), "回滚后 plist 必须复位")
            self.assertIn("bootstrap", ctx["log"].read_text())

    def test_rollback_enables_job_before_bootstrap(self) -> None:
        """2026-12-21 12:0x 真机实测的半回滚缺陷: --apply 刚 disable 过作业,
        回滚若不先 enable 就 bootstrap ⇒ launchd 拒绝 ⇒ 作业没回来(只剩 plist)。
        ⇒ 回滚必须 enable 在 bootstrap 之前。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = pathlib.Path(tmp)
            ctx = self._env(tmpdir, uid=0)
            self.assertEqual(self._run(ctx["env"], "--apply").returncode, 0)
            bak = next(iter(ctx["backup_dir"].glob("*.bak-*")))
            calls_before = ctx["log"].read_text()
            proc = self._run(ctx["env"], "--rollback", str(bak))
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            calls = ctx["log"].read_text()
            rollback_calls = calls[len(calls_before):]
            self.assertIn("enable", rollback_calls, "回滚必须先 enable 作业")
            self.assertIn("bootstrap", rollback_calls)
            self.assertLess(
                rollback_calls.index("enable"),
                rollback_calls.index("bootstrap"),
                "enable 必须早于 bootstrap, 否则 launchd 会拒绝 disabled 作业",
            )

    def test_rollback_cleans_matching_retired_copy(self) -> None:
        """回滚复位 plist 后, 内容一致的 *.retired-* 残留应被清掉(内容不同则保留)。"""
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = pathlib.Path(tmp)
            ctx = self._env(tmpdir, uid=0)
            self.assertEqual(self._run(ctx["env"], "--apply").returncode, 0)
            retired = next(iter(tmpdir.glob("*.retired-*")))
            bak = next(iter(ctx["backup_dir"].glob("*.bak-*")))
            proc = self._run(ctx["env"], "--rollback", str(bak))
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertTrue(ctx["plist"].is_file())
            self.assertFalse(retired.exists(), "内容一致的 retired 残留应被清理")