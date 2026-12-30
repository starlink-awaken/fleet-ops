"""Unit tests for tools/tailnet_forward.py (no network: subprocess is mocked)."""
import importlib.util
import subprocess
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "tools" / "tailnet_forward.py"
spec = importlib.util.spec_from_file_location("tailnet_forward", BIN)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def _completed(stdout="", rc=0):
    return subprocess.CompletedProcess(args=["tailscale"], returncode=rc,
                                       stdout=stdout, stderr="")


class ResolveTriStateTests(unittest.TestCase):
    """2026-12-24: 探测失败 ≠ 地址消失, 必须三态化。"""

    def test_ok_state_returns_the_100_address(self):
        with mock.patch.object(mod.subprocess, "run",
                                return_value=_completed("100.68.80.44\n")):
            status, ip = mod.resolve_tailnet_ipv4()
        self.assertEqual(status, "ok")
        self.assertEqual(ip, "100.68.80.44")

    def test_gone_state_when_daemon_answers_without_100_address(self):
        with mock.patch.object(mod.subprocess, "run",
                                return_value=_completed("fd7a:115c:a1e0::1\n")):
            status, ip = mod.resolve_tailnet_ipv4()
        self.assertEqual(status, "gone")
        self.assertIsNone(ip)

    def test_unknown_state_when_cli_times_out(self):
        boom = subprocess.TimeoutExpired(cmd="tailscale", timeout=10)
        with mock.patch.object(mod.subprocess, "run", side_effect=boom), \
                mock.patch.object(mod.time, "sleep", lambda _s: None):
            status, ip = mod.resolve_tailnet_ipv4()
        self.assertEqual(status, "unknown")
        self.assertIsNone(ip)

    def test_cli_nonzero_exit_is_unknown_not_gone(self):
        with mock.patch.object(mod.subprocess, "run",
                                return_value=_completed("", rc=1)), \
                mock.patch.object(mod.time, "sleep", lambda _s: None):
            status, ip = mod.resolve_tailnet_ipv4()
        self.assertEqual(status, "unknown")
        self.assertIsNone(ip)


class LivenessVerdictTests(unittest.TestCase):
    def test_probe_failure_alone_never_exits(self):
        for unknown in range(1, mod.UNKNOWN_TOLERANCE):
            self.assertEqual(mod.liveness_verdict(0, unknown), "continue")

    def test_repeated_gone_exits(self):
        self.assertEqual(mod.liveness_verdict(mod.MISS_TOLERANCE - 1, 0), "continue")
        self.assertEqual(mod.liveness_verdict(mod.MISS_TOLERANCE, 0), "gone")

    def test_long_probe_failure_escalates(self):
        self.assertEqual(mod.liveness_verdict(0, mod.UNKNOWN_TOLERANCE),
                         "unknown_timeout")


class RegressionGuardTests(unittest.TestCase):
    """锁死 2026-12-24 的事故形态, 防止回退。"""

    def test_source_has_no_bare_resolve_falsy_exit(self):
        src = BIN.read_text(encoding="utf-8")
        self.assertNotIn("if not resolve_tailnet_ipv4():", src)

    def test_resolve_timeout_is_not_the_old_5s(self):
        self.assertGreaterEqual(mod.RESOLVE_TIMEOUT, 10)

    def test_miss_tolerance_is_at_least_two(self):
        self.assertGreaterEqual(mod.MISS_TOLERANCE, 2)

    def test_exit_code_is_nonzero_on_gone(self):
        src = BIN.read_text(encoding="utf-8")
        self.assertIn("return 1", src)


class BindRetryTests(unittest.TestCase):
    """开机 utun 尚未挂好 tailnet IP 时，serve_port 必须重试而不是让线程死掉。"""

    def test_serve_port_retries_eaddrnotavail_then_serves(self):
        calls = {"bind": 0, "listen": 0}

        class FakeSock:
            def __init__(self, *a, **kw):
                pass

            def setsockopt(self, *a):
                pass

            def bind(self, addr):
                calls["bind"] += 1
                if calls["bind"] < 3:
                    raise OSError(49, "Can't assign requested address")

            def listen(self, n):
                calls["listen"] += 1

            def accept(self):
                raise OSError("stop accept loop")

            def close(self):
                pass

        with mock.patch.object(mod.socket, "socket", FakeSock), \
                mock.patch.object(mod.time, "sleep", lambda _s: None):
            mod.serve_port("100.106.3.109", 9100)

        self.assertEqual(calls["bind"], 3)
        self.assertEqual(calls["listen"], 1)
