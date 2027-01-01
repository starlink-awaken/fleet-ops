import os
import pathlib
import plistlib
import signal
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest.mock import patch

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
        #
        # 2026-12-31 根因定位（复现实验见当日记录）：父进程若存活多线程（整套单测的运行时/
        # 并发压力即如此），fork+exec 出的脚本 bash 会在 dyld 装载阶段概率性死锁（卡
        # `_dyld_start`，后续管道全空等），本机复现率约 10%。根因在宿主 OS 的多线程 fork
        # 语义，不在本仓代码；故此处按「可恢复的瞬时故障」处置：
        #   ① 独立会话/进程组启动，超时后按记录的 leader PID 连组杀掉 —— 否则只杀父 bash，
        #      管道里的假 launchctl/awk/ps 会残留成孤儿进程并持续累积（实测一次会话 30+）。
        #   ② 死锁发生在**任何变更动作之前**（stdout 未出现退役动作标记）才有界重试一次；
        #      已进入变更阶段绝不重试，直接失败并转储部分输出。
        outcome, timeout = self._run_once(env, args)
        if outcome is not None:
            return outcome
        stdout, stderr = self._text(timeout.stdout), self._text(timeout.stderr)
        mutated = "=== 执行退役 ===" in stdout or "[2/4]" in stdout or "[4/4]" in stdout
        if not mutated:
            outcome, timeout = self._run_once(env, args)
            if outcome is not None:
                return outcome
            stdout, stderr = self._text(timeout.stdout), self._text(timeout.stderr)
        raise AssertionError(
            f"retire-zombie-tailscaled 超时(60s), args={args}\n"
            f"--- 脚本部分 stdout ---\n{stdout}\n"
            f"--- 脚本部分 stderr ---\n{stderr}\n"
            "(用于定位挂死步骤; 单独重跑通过请把本段贴进台账)"
        )

    def _run_once(self, env, args):
        """跑一次脚本：成功返回 (CompletedProcess, None)；超时(已连组清理)返回 (None, TimeoutExpired)。

        用 `bash -c 'echo $$ > pidfile; exec bash script ...'`：被追踪的 bash 保持同一 PID，
        因此 pidfile 里就是独立会话的 leader PID（== PGID），超时后可精确连组杀。
        """
        with tempfile.TemporaryDirectory(prefix="rz-pid-") as directory:
            pidfile = pathlib.Path(directory) / "pid"
            run_env = dict(env)
            run_env["TS_TEST_PIDFILE"] = str(pidfile)
            command = ["bash", "-c", 'echo $$ > "$TS_TEST_PIDFILE"; exec bash "$0" "$@"',
                       str(SCRIPT), *args]
            try:
                completed = subprocess.run(
                    command, capture_output=True, text=True, env=run_env, check=False,
                    timeout=60, stdin=subprocess.DEVNULL, start_new_session=True,
                )
                return completed, None
            except subprocess.TimeoutExpired as exc:
                self._kill_recorded_group(pidfile)
                return None, exc

    @staticmethod
    def _kill_recorded_group(pidfile):
        try:
            pid = int(pidfile.read_text().strip())
        except (OSError, ValueError):
            return
        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    @staticmethod
    def _text(value):
        if isinstance(value, bytes):
            return value.decode("utf-8", "replace")
        return value or ""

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
    # ── 死锁缓解的确定性单元用例(不打真实进程) ──────────────────────────

    def test_timeout_before_mutation_retries_once(self):
        outcomes = [
            (None, subprocess.TimeoutExpired(cmd="bash", timeout=60, output="=== 目标 ===\n", stderr="")),
            (subprocess.CompletedProcess(["bash"], 0, "second-attempt-ok", ""), None),
        ]
        with patch.object(RetireZombieTailscaledTests, "_run_once", side_effect=outcomes):
            out = self._run({"PATH": ""}, "--dry-run")
        self.assertEqual(out.returncode, 0)
        self.assertEqual(out.stdout, "second-attempt-ok")

    def test_timeout_after_mutation_is_not_retried(self):
        calls = {"n": 0}

        def only_once(env, args):
            calls["n"] += 1
            return (None, subprocess.TimeoutExpired(
                cmd="bash", timeout=60, output="=== 目标 ===\n=== 执行退役 ===\n", stderr="boom"))

        with patch.object(RetireZombieTailscaledTests, "_run_once", side_effect=only_once):
            with self.assertRaises(AssertionError) as caught:
                self._run({"PATH": ""}, "--apply")
        self.assertEqual(calls["n"], 1, "已进入变更阶段不得重试")
        self.assertIn("=== 执行退役 ===", str(caught.exception))

    def test_kill_recorded_group_signals_the_recorded_pid(self):
        with tempfile.TemporaryDirectory() as directory:
            pidfile = pathlib.Path(directory) / "pid"
            pidfile.write_text("424242")
            with patch.object(os, "killpg", lambda pid, sig: self.assertEqual(
                    (pid, sig), (424242, signal.SIGKILL))) as _:
                self._kill_recorded_group(pidfile)

    def test_missing_pidfile_is_a_noop_not_a_crash(self):
        with tempfile.TemporaryDirectory() as directory:
            self._kill_recorded_group(pathlib.Path(directory) / "absent")


if __name__ == "__main__":
    unittest.main()
