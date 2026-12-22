"""apply_tailscale_services 在「本机没有 tailscale」时的降级契约（2026-12-22 §5.9 二十五）。

真机踩过的坑：tailscale_runtime 重构后，`local_ips()` 里的**解析调用**
（tailscale_command → 本机没 tailscale CLI ⇒ 抛 FileNotFoundError）落在 try 之外
⇒ CI runner（ubuntu-latest，没有 tailscale）上 apply_tailscale_services 整条崩
（CI 里是 ERROR 不是 FAIL；本机装了 tailscale ⇒ **本地绿、CI 红**，最难查的那一类）。

本用例**与本机装没装 tailscale 无关**：直接把解析函数 fake 成抛异常。
"""
from __future__ import annotations

import unittest
from unittest import mock

from tools import apply_tailscale_services as ats


class LocalIpsDegradesWithoutTailscale(unittest.TestCase):
    """取不到 tailnet 地址时只当没有，回环仍然成立 —— 绝不许整条工具崩掉。"""

    def test_local_ips_survives_missing_tailscale_cli(self):
        boom = FileNotFoundError("tailscale CLI 不存在或不在 PATH")
        with mock.patch.object(ats, "_ts_cmd", side_effect=boom):
            ips = ats.local_ips()
        self.assertEqual(ips, {"127.0.0.1", "::1"})

    def test_ts_cmd_seam_turns_missing_binary_into_none(self):
        """接缝层：runtime 抛 FileNotFoundError ⇒ 翻译成 None。

        两个调用点写的都是 if cmd is not None: ⇒ 异常在接缝上翻译一次就够，
        调用点不必各自 try/except（漏一处就是 CI 上那种 ERROR）。
        """
        boom = FileNotFoundError("tailscale CLI 不存在或不在 PATH")
        with mock.patch.object(ats, "_ts_cmd_impl", side_effect=boom):
            self.assertIsNone(ats._ts_cmd("status", "--json"))

    def test_local_ips_still_reads_real_output_when_available(self):
        def fake_cmd(*args):
            return ["/usr/bin/tailscale", "ip", "-4"]

        class _Proc:
            returncode = 0
            stdout = "100.64.110.118\n"

        with mock.patch.object(ats, "_ts_cmd", side_effect=fake_cmd), \
             mock.patch.object(ats.subprocess, "run", return_value=_Proc()):
            ips = ats.local_ips()
        self.assertIn("100.64.110.118", ips)
        self.assertIn("127.0.0.1", ips)


if __name__ == "__main__":
    unittest.main()
