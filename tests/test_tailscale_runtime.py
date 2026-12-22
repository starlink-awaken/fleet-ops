"""统一 Tailscale CLI/socket 解析的回归测试。"""
from __future__ import annotations

import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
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


if __name__ == "__main__":
    unittest.main()
