"""服务迁移后的注册表接缝合同（中枢已落到 unit-ops-01）。

## 背景（2026-12-21 真机实测钉死）

2026-12-18 的 de-mac 迁移把六条 T0 服务带离 unit-mac-03；2026-12-21 的注册表提交
（ae99b1c）把它们的唯一登记归属统一改为 unit-ops-01（100.111.221.105）。同日在
site LAN 上实测 unit-ops-01（192.168.77.31）：

  - 6 个 systemd 单元在跑，单元名自述 "migrated from Mac"：
    fleet-hawkui / fleet-world-observatory / fleet-ops-console /
    fleet-services-api / fleet-fleet-hub / fleet-model-fleet；
  - 127.0.0.1 上 3000/18633/18634/18636/18637/18690 全部 LISTEN（python3）；
  - `tailscale serve status` 显示 7 个 svc: 声明（hawkui-fleet / world-observatory /
    ops-console / services-api / fleet-hub / model-fleet / genesis-metrics-exporter）
    ⇒ **VIP 代理点锚在 unit-ops-01**；
  - 反证：fleet-svc-a（192.168.77.205）上无这些端口的监听、无对应 systemd 单元
    ⇒「服务在 fleet-svc-a/b」的说法已过期（注册表曾一度登记到那里）。

本测试锁住三件事：
  1. 六条 T0 服务的唯一登记归属是 unit-ops-01（地址/端口/暴露口径齐全）；
  2. unit-mac-04 上的旧 standby 别名（ops-console-local / services-api-standby /
     fleet-hub-standby）**不得复活**（2026-12-21 已按幽灵条目删除）；
  3. unit-mac-04 仍标 expose=none 的条目对应后端端口为 8000 / 7431 / 9000——
     3000（hawkui-fleet）与 9115（genesis-blackbox）已迁出；9000（omlx-router）2026-12-25 实测后端绑 127.0.0.1。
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

# 六条中枢服务的唯一登记归属（2026-12-21 实测：unit-ops-01 上 systemd 单元 + serve 声明都在）
# tier 逐条对齐注册表：五条面板是 T0，model-fleet 是 T2（模型服务，非中枢面板）
MIGRATED = {
    "hawkui-fleet": ("unit-ops-01", "100.111.221.105", 3000, "T0"),
    "world-observatory": ("unit-ops-01", "100.111.221.105", 18633, "T0"),
    "ops-console": ("unit-ops-01", "100.111.221.105", 18634, "T0"),
    "services-api": ("unit-ops-01", "100.111.221.105", 18636, "T0"),
    "fleet-hub": ("unit-ops-01", "100.111.221.105", 18637, "T0"),
    "model-fleet": ("unit-ops-01", "100.111.221.105", 18690, "T2"),
}

# 已删除的 unit-mac-04 standby 别名（2026-12-21 按幽灵条目删除，不得复活）
RETIRED_ALIASES = ("ops-console-local", "services-api-standby", "fleet-hub-standby")


class ServiceMigrationRegistryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.services = {
            item["name"]: item
            for item in tomllib.loads(REGISTRY.read_text(encoding="utf-8"))["service"]
        }

    def test_migrated_services_have_one_canonical_host(self):
        for name, (host, address, port, tier) in MIGRATED.items():
            with self.subTest(name=name):
                service = self.services.get(name)
                self.assertIsNotNone(service, f"{name} 应仍在注册表")
                self.assertEqual(service.get("host"), host)
                self.assertEqual(service.get("address"), address)
                self.assertEqual(service.get("local_port"), port)
                self.assertEqual(service.get("expose"), "serve")
                self.assertEqual(service.get("tier"), tier)
                self.assertTrue(str(service.get("health_path", "")).startswith("/"))

    def test_retired_standby_aliases_do_not_reappear(self):
        names = set(self.services)
        for name in RETIRED_ALIASES:
            self.assertNotIn(name, names)

    def test_all_migrated_services_have_explicit_owner(self):
        for name in MIGRATED:
            owner = self.services[name].get("owner")
            self.assertIsInstance(owner, str)
            self.assertTrue(owner.strip())

    def test_unit_mac04_none_entries_are_loopback_only(self):
        """unit-mac-04 上仍标 none 的条目对应后端端口为 8000 / 7431 / 9000。

        3000（hawkui-fleet）与 9115（genesis-blackbox）已迁出 unit-mac-04；
        2026-12-25 实测 omlx-router（9000）后端仅绑 127.0.0.1:9000，由 2604324 订正为 none。
        集合变了必须按实测绑定重新核对 expose 口径，而不是照抄旧集合。
        """
        sm = [s for s in tomllib.loads(REGISTRY.read_text(encoding="utf-8"))["service"]
              if s.get("host") == "unit-mac-04" and s.get("expose") == "none"]
        ports = {s["local_port"] for s in sm}
        self.assertEqual(ports, {8000, 7431, 9000},
                         "unit-mac-04 的 none 条目集合变了：请按实测绑定重新核对 expose 口径")


class NativeApplyNeverServesTest(unittest.TestCase):
    """expose=native 的条目在 --apply 下绝不能下发 serve --bg（只做直连探测）。"""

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
        # ops-origin-unit-ops-01 已于 2026-12-25 订正为 expose=none；动态选取现存 native 条目验证同一契约
        entries = tomllib.loads(REGISTRY.read_text(encoding="utf-8"))["service"]
        name = next((s["name"] for s in entries if s.get("expose") == "native"), None)
        self.assertIsNotNone(name, "注册表至少应存在一条 expose=native 条目供契约测试")
        rc, calls, out = self._run_apply(name)
        self.assertEqual(rc, 0, f"{name} --apply 应成功返回 0")
        self.assertEqual([c for c in calls if "serve --bg" in c], [],
                         f"{name} 是 native，绝不应下发 serve --bg")
        self.assertIn("[native]", out)


if __name__ == "__main__":
    unittest.main()
