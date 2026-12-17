"""P3 对齐回归：unit-mac-04 上绑 tailnet IP 的备用条目写实为 expose=native。

## 背景（2026-12-17 实测）

ops-console-local(18634)、services-api-standby(18636)、fleet-hub-standby(18637)
三条目原标 expose="none"（「不暴露」），但实测进程均绑 tailnet IP 100.106.3.109
（非回环），从本机直连可达（/=200、/v1/services=200、/=200）。属主裁定 P3 对齐为
expose="native"（直连可达、不 serve）。

本测试锁住两件事：
  1. 三条目保持 expose=native（回退成 none 会让 --check 跳过真实暴露面）；
  2. native 分支在 --apply 下绝不发出 `serve --bg`（只做直连探测）。
"""
from __future__ import annotations

import contextlib
import io
import pathlib
import sys
import tomllib
import unittest
from unittest import mock

from tools import apply_tailscale_services as ats

REPO = pathlib.Path(__file__).resolve().parent.parent
REGISTRY = REPO / "config" / "tailscale-service-registry.toml"

NATIVE_PORTS = {
    "ops-console-local": 18634,
    "services-api-standby": 18636,
    "fleet-hub-standby": 18637,
}


class StandbyNativeEntriesTest(unittest.TestCase):
    def test_three_entries_are_native(self):
        sm = {s["name"]: s for s in tomllib.loads(REGISTRY.read_text(encoding="utf-8"))["service"]}
        for name, port in NATIVE_PORTS.items():
            s = sm.get(name)
            self.assertIsNotNone(s, f"{name} 应仍在注册表")
            self.assertEqual(s.get("expose"), "native",
                             f"{name} 绑 tailnet IP，应保持 expose=native（不得回退为 none）")
            self.assertEqual(s.get("local_port"), port)
            self.assertTrue(str(s.get("health_path", "")).startswith("/"), f"{name} health_path 需以 / 开头")
            self.assertNotEqual(s.get("expected"), "stopped", f"{name} 进程在跑，不得标 expected=stopped")

    def test_no_expose_none_entry_owns_a_tailnet_bound_port(self):
        """对齐后：unit-mac-04 上仍标 none 的条目只应是回环绑定（3000/8000/9115/7431）。"""
        sm = [s for s in tomllib.loads(REGISTRY.read_text(encoding="utf-8"))["service"]
              if s.get("host") == "unit-mac-04" and s.get("expose") == "none"]
        ports = {s["local_port"] for s in sm}
        self.assertEqual(ports, {3000, 8000, 9115, 7431},
                         "unit-mac-04 的 none 条目集合变了：请按实测绑定重新核对 expose 口径")


class NativeApplyNeverServesTest(unittest.TestCase):
    def _run_apply(self, name):
        calls = []

        def fake_ssh(host, command, timeout=40):
            calls.append(command)
            return (0, "")

        def fake_ssh_stdout(host, command, timeout=40):
            calls.append(command)
            return (0, "{}" if "serve status" in command else "tailscale")

        buf = io.StringIO()
        with mock.patch.object(ats, "ssh", fake_ssh), \
                mock.patch.object(ats, "ssh_stdout", fake_ssh_stdout), \
                mock.patch.object(ats, "port_on_tailnet", lambda *a, **k: True), \
                mock.patch.object(sys, "argv",
                                  ["apply_tailscale_services.py", "--apply", "--only", name]):
            with contextlib.redirect_stdout(buf):
                rc = ats.main()
        return rc, calls, buf.getvalue()

    def test_native_apply_issues_no_serve_bg(self):
        for name in NATIVE_PORTS:
            rc, calls, out = self._run_apply(name)
            self.assertEqual(rc, 0, f"{name} --apply 应成功返回 0")
            self.assertEqual([c for c in calls if "serve --bg" in c], [],
                             f"{name} 是 native，绝不应下发 serve --bg")
            self.assertIn("[native]", out)


if __name__ == "__main__":
    unittest.main()
