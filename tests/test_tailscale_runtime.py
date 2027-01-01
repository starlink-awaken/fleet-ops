"""统一 Tailscale CLI/socket 解析的回归测试。"""
from __future__ import annotations

import os
import socket
import sys
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import tailscale_runtime  # type: ignore[import-not-found]


class TailscaleRuntimeTests(unittest.TestCase):
    def test_explicit_environment_overrides_candidates(self):
        with mock.patch.dict(
            os.environ,
            {"TAILSCALE_BIN": "/custom/tailscale", "TAILSCALE_SOCKET": "/tmp/custom.sock"},
            clear=False,
        ):
            self.assertEqual(tailscale_runtime.resolve_tailscale_bin(), "/custom/tailscale")
            self.assertEqual(tailscale_runtime.resolve_tailscale_socket(), "/tmp/custom.sock")
            self.assertEqual(
                tailscale_runtime.tailscale_command("status", "--json"),
                ["/custom/tailscale", "--socket=/tmp/custom.sock", "status", "--json"],
            )

    def test_socket_requires_a_real_unix_socket(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "tailscaled.sock")
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                listener.bind(path)
                with (
                    mock.patch.dict(os.environ, {"TAILSCALE_SOCKET": ""}, clear=False),
                    mock.patch.object(
                        tailscale_runtime,
                        "TAILSCALE_SOCKET_CANDIDATES",
                        (path, str(Path(tmp) / "missing.sock")),
                    ),
                ):
                    self.assertEqual(tailscale_runtime.resolve_tailscale_socket(), path)
            finally:
                listener.close()

    def test_missing_binary_is_diagnostic(self):
        with (
            mock.patch.dict(os.environ, {"TAILSCALE_BIN": ""}, clear=False),
            mock.patch.object(tailscale_runtime, "TAILSCALE_BIN_CANDIDATES", ()),
            mock.patch("tailscale_runtime.shutil.which", return_value=None),
            self.assertRaisesRegex(FileNotFoundError, "tailscale CLI"),
        ):
            tailscale_runtime.tailscale_command("status")

    def test_socket_wrapper_is_not_given_a_second_socket_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            wrapper = Path(tmp) / "tailscale"
            wrapper.write_text("#!/bin/sh\nexec /opt/homebrew/bin/tailscale --socket=/var/run/tailscale.brew.sock \"$@\"\n")
            wrapper.chmod(0o755)
            with mock.patch.dict(
                os.environ,
                {"TAILSCALE_BIN": str(wrapper), "TAILSCALE_SOCKET": "/tmp/real.sock"},
                clear=False,
            ):
                self.assertEqual(
                    tailscale_runtime.tailscale_command("status"),
                    [str(wrapper), "status"],
                )

    def test_ops_callers_use_shared_runtime(self):
        for name in ("ops_console.py", "ops_hub_drill.py"):
            body = (ROOT / "tools" / name).read_text(encoding="utf-8")
            self.assertIn("tailscale_command", body)
            self.assertNotIn('TS_BIN = "/opt/homebrew/bin/tailscale"', body)
            self.assertNotIn('TS_SOCKET = "/var/run/tailscale.brew.sock"', body)

    def test_no_caller_hardcodes_a_single_tailscale_path(self):
        """2026-12-22 §0.91 同源：CLI/socket 一律经 runtime 解析。

        硬编码单一路径会在换机/换 socket 时**静默失效**（collect Peer 恒空就是
        这么来的）。这里钉住：三个 ops 调用方必须引用 runtime，且不得把
        `/opt/homebrew/bin/tailscale` 当作唯一入口。
        """
        callers = (
            "ops_console.py",
            "ops_hub_drill.py",
            "discover_services.py",
            "apply_tailscale_services.py",
            "anycast_http_probe.py",
        )
        for name in callers:
            body = (ROOT / "tools" / name).read_text(encoding="utf-8")
            self.assertIn("tailscale_runtime", body, f"{name} 必须引用 tailscale_runtime")
        for name in ("discover_services.py", "apply_tailscale_services.py"):
            body = (ROOT / "tools" / name).read_text(encoding="utf-8")
            self.assertNotIn(
                'ts = "/opt/homebrew/bin/tailscale"',
                body,
                f"{name} 不得把 CLI 路径写死为单值",
            )
            self.assertNotIn(
                '["tailscale", "ip", "-4"], ["/opt/homebrew/bin/tailscale", "ip", "-4"]',
                body,
                f"{name} 不得用写死的双候选调用 tailscale ip",
            )


if __name__ == "__main__":
    unittest.main()
