"""config/exposure.toml ↔ 服务注册表 ↔ 固定探测传输 的一致性契约。

## 为什么要有这条契约

2026-12-21 补齐注册表配套项时发现：IPv6 入站暴露探测的**端口清单**在三个地方各写一份：

  1. `config/exposure.toml`                        —— 探测配置（探测点/端口/zone）
  2. `tools/v6_fixed_transport.py` 的 `PORTS`      —— 固定模式的本地契约
  3. 远端观察脚本 `fleet_v6_fixed_probe.py` 的 `PORTS` —— **仓内无副本**（截至 2026-12-21）

仓内没有任何校验把仓内那两份绑在一起 ⇒ 任一处漂移只会让探测结果变成 UNKNOWN
（fail-closed，不会假绿，但等于探测失明且无人知情）。固定模式启动时 v6_exposure 会
断言一次，但那是**运行时**；这里补上 CI 门禁。

同时钉住"注册表 ↔ exposure.toml 配套关系"的机器可判定义：

  注册表里落在 exposure.toml 探测 zone(home/mobile) 的服务，其 local_port
  必须被 exposure.toml 的 ports 覆盖 —— 注册表新增一个家侧监听口而忘了补探测端口
  ⇒ 本测试红。这就是"补齐配套项"的可执行定义。
"""
from __future__ import annotations

import pathlib
import sys
import tomllib
import unittest

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

import v6_fixed_transport  # noqa: E402

EXPOSURE = REPO / "config" / "exposure.toml"
REGISTRY = REPO / "config" / "tailscale-service-registry.toml"
HOSTS = REPO / "inventory" / "hosts.toml"


def _host_zones() -> dict[str, str]:
    """id / access_name / tailnet_name → zone（三重索引，与 norm_check 同口径）。"""
    hosts = tomllib.loads(HOSTS.read_text(encoding="utf-8"))["host"]
    idx: dict[str, str] = {}
    for h in hosts:
        for key in ("id", "access_name", "tailnet_name"):
            if h.get(key):
                idx.setdefault(h[key], h.get("zone", ""))
    return idx


class ExposurePortsContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cfg = tomllib.loads(EXPOSURE.read_text(encoding="utf-8"))
        cls.ports = list(cfg["ports"])
        cls.zones = set(cfg["zones"])
        cls.vantages = set(cfg["vantages"])
        cls.services = tomllib.loads(REGISTRY.read_text(encoding="utf-8"))["service"]
        cls.host_zone = _host_zones()

    def test_exposure_ports_match_fixed_transport(self):
        self.assertEqual(
            tuple(self.ports), v6_fixed_transport.PORTS,
            "exposure.toml 的 ports 与固定传输的 PORTS 漂移了（固定模式启动时会直接拒绝）")

    def test_vantages_match_fixed_transport(self):
        self.assertEqual(self.vantages, set(v6_fixed_transport.PROFILES),
                         "exposure.toml 的 vantages 与固定传输的 PROFILES 漂移了")

    def test_fixed_assets_are_in_probed_zones(self):
        for asset in sorted(v6_fixed_transport.ASSETS):
            self.assertIn(self.host_zone.get(asset), self.zones,
                          f"固定探测资产 {asset} 的 zone 不在 exposure.toml 的 zones 里（探测会空转）")

    def test_registry_ports_on_probed_zones_are_covered(self):
        """注册表在探测 zone 的监听口 ⊆ 探测端口 —— 这就是"配套"关系。"""
        missing: dict[int, list[str]] = {}
        for s in self.services:
            if self.host_zone.get(s.get("host", "")) not in self.zones:
                continue
            port = s.get("local_port")
            if port is None or port in self.ports:
                continue
            missing.setdefault(int(port), []).append(str(s.get("name")))
        self.assertEqual(missing, {},
                         f"注册表在 {sorted(self.zones)} 区的监听口未被 exposure.toml 覆盖：{missing}")


if __name__ == "__main__":
    unittest.main()
