"""tests/_run_guard.py 的确定性用例：超时重试、有输出不重试、按组清理。"""
import pathlib
import signal
import subprocess
import sys
import tempfile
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
