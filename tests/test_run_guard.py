"""tests/_run_guard.py 的确定性用例：超时重试、有输出不重试、按组清理。"""
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import _run_guard  # noqa: E402


def _timeout(stdout="", stderr=""):
    return subprocess.TimeoutExpired(cmd="bash", timeout=1, output=stdout, stderr=stderr)


class RunGuardTests(unittest.TestCase):
    def test_zero_output_timeout_retries_once_and_returns_second_result(self):
        outcomes = [_timeout(), subprocess.CompletedProcess(["cmd"], 0, "ok", "")]
        calls = []

        def fake(*args, **kwargs):
            calls.append(args)
            return outcomes[min(len(calls) - 1, len(outcomes) - 1)]

        with patch.object(_run_guard, "_run_once", side_effect=fake):
            result = _run_guard.run(["cmd"], timeout=1)
        self.assertEqual(len(calls), 2)
        self.assertEqual(result.returncode, 0)

    def test_two_consecutive_stalls_third_attempt_succeeds(self):
        # 连续两次零输出超时(装载期停滞)后第三次成功仍应救回
        outcomes = [_timeout(), _timeout(), subprocess.CompletedProcess(["cmd"], 0, "ok", "")]
        calls = []

        def fake(*args, **kwargs):
            calls.append(args)
            return outcomes[min(len(calls) - 1, len(outcomes) - 1)]

        with patch.object(_run_guard, "_run_once", side_effect=fake):
            result = _run_guard.run(["cmd"], timeout=1)
        self.assertEqual(len(calls), 3)
        self.assertEqual(result.returncode, 0)

    def test_three_consecutive_stalls_raise_honestly(self):
        # 连续三次零输出超时 ⇒ 如实抛错(不是无限重试)
        calls = []

        def fake(*args, **kwargs):
            calls.append(args)
            return _timeout()

        with patch.object(_run_guard, "_run_once", side_effect=fake):
            with self.assertRaises(subprocess.TimeoutExpired):
                _run_guard.run(["cmd"], timeout=1)
        self.assertEqual(len(calls), 3)

    def test_timeout_with_output_is_not_retried(self):
        calls = []

        def fake(*args, **kwargs):
            calls.append(args)
            return _timeout(stdout="=== 执行退役 ===\n")

        with patch.object(_run_guard, "_run_once", side_effect=fake):
            with self.assertRaises(subprocess.TimeoutExpired):
                _run_guard.run(["cmd"], timeout=1)
        self.assertEqual(len(calls), 1, "已有输出的挂起必须如实失败, 不得重试")

    def test_internal_timeout_text_retries_once(self):
        outcomes = [
            subprocess.CompletedProcess(["cmd"], 2, "", "Command 'x' timed out after 15 seconds"),
            subprocess.CompletedProcess(["cmd"], 1, "DRIFT", ""),
        ]
        calls = []

        def fake(*args, **kwargs):
            calls.append(args)
            return outcomes[min(len(calls) - 1, len(outcomes) - 1)]

        with patch.object(_run_guard, "_run_once", side_effect=fake):
            result = _run_guard.run(["cmd"], timeout=1)
        self.assertEqual(len(calls), 2)
        self.assertEqual(result.returncode, 1)

    def test_retry_can_be_disabled(self):
        calls = []

        def fake(*args, **kwargs):
            calls.append(args)
            return _timeout()

        with patch.object(_run_guard, "_run_once", side_effect=fake):
            with self.assertRaises(subprocess.TimeoutExpired):
                _run_guard.run(["cmd"], timeout=1, retry_on_timeout=False)
        self.assertEqual(len(calls), 1)

    def test_kill_recorded_group_signals_the_recorded_leader(self):
        with tempfile.TemporaryDirectory() as directory:
            pidfile = pathlib.Path(directory) / "pid"
            pidfile.write_text("424242")
            seen = []
            with patch.object(_run_guard.os, "killpg", lambda pid, sig: seen.append((pid, sig))):
                _run_guard._kill_recorded_group(pidfile)
        self.assertEqual(seen, [(424242, signal.SIGKILL)])

    def test_missing_or_garbage_pidfile_is_a_noop(self):
        with tempfile.TemporaryDirectory() as directory:
            _run_guard._kill_recorded_group(pathlib.Path(directory) / "absent")
            garbage = pathlib.Path(directory) / "garbage"
            garbage.write_text("not-a-pid")
            with patch.object(_run_guard.os, "killpg") as killpg:
                _run_guard._kill_recorded_group(garbage)
            killpg.assert_not_called()

    def test_wrapper_keeps_pgid_records_leader_pid_and_passes_arguments(self):
        """包装 bash 用 exec 保持同一 PID ⇒ pidfile 里就是独立会话 leader(=PGID)。"""
        with tempfile.TemporaryDirectory() as directory:
            marker = pathlib.Path(directory) / "args"
            argv = [sys.executable, "-c",
                    "import sys, pathlib; pathlib.Path(sys.argv[1]).write_text('|'.join(sys.argv[2:]))",
                    str(marker), "a b", "c"]
            result = _run_guard.run(argv, timeout=30, capture_output=True, text=True)
            payload = marker.read_text()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(payload, "a b|c")


if __name__ == "__main__":
    unittest.main()


class CompatibilityAuditTests(unittest.TestCase):
    """守卫与仓内全部 subprocess.run 调用形状的静态契约（防未来漂移）。"""

    def test_no_unsupported_kwargs_or_positional_extra_args(self):
        # 全仓测试的 subprocess.run 只允许守卫白名单 kwargs + 仅 argv 一个位置参数。
        # 有人新加 shell=/preexec_fn/pass_fds 或第二个位置参数时，本契约红——
        # 届时须先扩 _run_guard 的 posix_spawn 白名单（或改造调用方）。
        import ast
        from pathlib import Path
        supported = {"capture_output", "check", "cwd", "encoding", "env", "errors",
                     "start_new_session", "stdin", "text", "timeout", "input",
                     "stdout", "stderr"}
        bad = []
        for path in sorted(Path(__file__).resolve().parent.glob("test_*.py")):
            if path.name == Path(__file__).name:
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr == "run"
                        and isinstance(node.func.value, ast.Name)
                        and node.func.value.id == "subprocess"):
                    if len(node.args) > 1:
                        bad.append((path.name, f"positional args x{len(node.args)}"))
                    for kw in node.keywords:
                        if kw.arg is not None and kw.arg not in supported:
                            bad.append((path.name, kw.arg))
        self.assertEqual(bad, [], f"存在守卫不支持的调用形状: {bad}")


class PosixSpawnPathTests(unittest.TestCase):
    def test_start_new_session_is_accepted_on_both_paths(self):
        # 调用方显式传 start_new_session=True 不得报 TypeError（守卫本就独立会话）
        argv = [sys.executable, "-c", "import os, sys; print(os.getpid() == os.getsid(0))"]
        result = _run_guard.run(argv, timeout=30, capture_output=True, text=True,
                                start_new_session=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("True", result.stdout, "子进程应是自己的会话组长")

    def test_input_still_works_through_the_subprocess_fallback(self):
        argv = [sys.executable, "-c", "import sys; data=sys.stdin.read(); print('got:'+data)"]
        result = _run_guard.run(argv, timeout=30, input="hello", capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("got:hello", result.stdout)

    def test_check_true_raises_called_process_error(self):
        argv = [sys.executable, "-c", "import sys; print('bad'); sys.exit(7)"]
        with self.assertRaises(subprocess.CalledProcessError) as caught:
            _run_guard.run(argv, timeout=30, capture_output=True, text=True, check=True)
        self.assertEqual(caught.exception.returncode, 7)
        self.assertIn("bad", caught.exception.output)

    def test_cwd_is_honoured(self):
        with tempfile.TemporaryDirectory() as directory:
            argv = [sys.executable, "-c", "import os; print(os.getcwd())"]
            result = _run_guard.run(argv, timeout=30, capture_output=True, text=True, cwd=directory)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(pathlib.Path(result.stdout.strip()).resolve(),
                         pathlib.Path(directory).resolve())

    def test_binary_output_without_text(self):
        argv = [sys.executable, "-c", "print('bytes')"]
        result = _run_guard.run(argv, timeout=30, capture_output=True)
        self.assertIsInstance(result.stdout, bytes)
        self.assertIn(b"bytes", result.stdout)

    def test_missing_environment_is_inherited_and_overrides_applied(self):
        argv = [sys.executable, "-c", "import os; print(os.environ.get('GUARD_PROBE'))"]
        with patch.dict(os.environ, {"GUARD_PROBE": "parent"}):
            result = _run_guard.run(argv, timeout=30, capture_output=True, text=True,
                                    env=dict(os.environ, GUARD_PROBE="child"))
        self.assertIn("child", result.stdout)

    def test_real_timeout_kills_the_whole_group(self):
        marker = tempfile.mkdtemp(prefix="guard-group-")
        pidfile = os.path.join(marker, "child.pid")
        script = (
            "sleep 30 & echo $! > " + pidfile + " & wait"
        )
        with self.assertRaises(subprocess.TimeoutExpired):
            _run_guard.run(["bash", "-c", script], timeout=0.6)
        try:
            time.sleep(0.2)
            child = pathlib.Path(pidfile).read_text().strip()
            with self.assertRaises(ProcessLookupError):
                os.kill(int(child), 0)
        finally:
            import shutil
            shutil.rmtree(marker, ignore_errors=True)
