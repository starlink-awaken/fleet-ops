"""网关 upstream 后端清单的三方一致性契约（BACKENDS ↔ 注册表 ↔ 仓内配置）。

## 为什么要有这条契约

2026-12-21 实测：de-mac 迁移把六条中枢服务从 unit-mac-03 搬到 unit-ops-01 之后，
**网关的 nginx 配置仍在指 unit-mac-03 (100.93.88.38)**（那台的六旧实例
2026-12-18 已退役）⇒ 网关必然 502。而**仓内没有任何检查发现过这件事**：
注册表说服务在 unit-ops-01，仓内配置说后端在 unit-mac-03，两边长期不一致却没人报错。

根因是"后端清单"在三处各写一份：
  1. `tools/gateway_failover.py` 的 `BACKENDS`（渲染/收敛的真源）
  2. `config/tailscale-service-registry.toml`（服务注册表：谁在哪、什么端口）
  3. `config/fleet-gateway.conf`（仓内网关配置；由 deploy-gateway.sh 直接上线）

本测试把三处绑在一起，任何一处漂移立即变红。

## 顺带钉住的几条硬约束（都是实测踩出来的）
- serve **按 Host 路由**且原样透传 Host ⇒ Host 头必须等于后端节点的 MagicDNS 名
- 网关**没有 MagicDNS** ⇒ upstream 只能写 tailnet IP，不能写 *.ts.net
- 挂死 backup（备用实例实测不可服务）不许留在 upstream 里 ⇒ 只认 BACKENDS 表
"""
from __future__ import annotations

import pathlib
import re
import sys
import tomllib
import unittest

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tools"))

from tools import gateway_failover as gf  # noqa: E402

REGISTRY = REPO / "config" / "tailscale-service-registry.toml"
GW_CONF = REPO / "config" / "fleet-gateway.conf"

# 网关代理的 5 条服务 ↔ upstream 名 ↔ 注册表服务名
UPSTREAM_TO_SERVICE = {
    "ops_console_be": "ops-console",
    "services_api_be": "services-api",
    "fleet_hub_be": "fleet-hub",
    "hawkui_be": "hawkui-fleet",
    "observatory_be": "world-observatory",
}

# 已退役/不可服务的后端（2026-12-21 实测）：写进任何 upstream 都是死路由
RETIRED_BACKEND_IPS = ("100.93.88.38", "100.106.3.109")
RETIRED_HOST_NAMES = ("unit-mac-03", "unit-mac-04")

TAILNET_SUFFIX = ".starling-lungfish.ts.net"


def _registry_services() -> dict[str, dict]:
    data = tomllib.loads(REGISTRY.read_text(encoding="utf-8"))
    return {s["name"]: s for s in data.get("service", [])}


def _upstream_servers(conf: str) -> dict[str, list[tuple[str, int]]]:
    """从 nginx 配置里抽出 {upstream 名: [(ip, port), ...]}（去掉 backup 标记）。"""
    out: dict[str, list[tuple[str, int]]] = {}
    for m in re.finditer(r"^upstream (\w+) \{(.*?)^\}", conf, re.S | re.M):
        servers = []
        for line in m.group(2).splitlines():
            line = line.strip()
            if not line.startswith("server "):
                continue
            hostport = line.split()[1]
            ip, port = hostport.rsplit(":", 1)
            servers.append((ip, int(port)))
        out[m.group(1)] = servers
    return out


class GatewayBackendContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.services = _registry_services()
        cls.conf = GW_CONF.read_text(encoding="utf-8")
        cls.conf_upstreams = _upstream_servers(cls.conf)

    # ── 1) BACKENDS ↔ 注册表 ──────────────────────────────────────────
    def test_backends_match_registry(self):
        """每个 upstream 的主后端 == 注册表里该服务的 address + local_port。"""
        problems = []
        for up, svc_name in UPSTREAM_TO_SERVICE.items():
            servers = gf.BACKENDS.get(up)
            self.assertTrue(servers, f"BACKENDS 缺少 upstream {up}")
            primary = [s for s in servers if s[0] == "primary"]
            self.assertEqual(len(primary), 1,
                             f"{up} 必须恰好一个 primary（实测只有一条活路时也不要挂死备）：{servers}")
            role, ip, port = primary[0]
            svc = self.services.get(svc_name)
            self.assertIsNotNone(svc, f"注册表里没有服务 {svc_name}")
            self.assertEqual(ip, svc.get("address"),
                             f"{up}({svc_name}) 的后端 IP 与注册表不符")
            self.assertEqual(port, int(svc.get("local_port")),
                             f"{up}({svc_name}) 的后端端口与注册表 local_port 不符")
            self.assertEqual(svc.get("host"), gf.HUB_HOST,
                             f"{svc_name} 在注册表里的宿主是 {svc.get('host')}，"
                             f"但网关后端指向 {gf.HUB_HOST} ⇒ 两处已漂移")
            problems.append((up, ip, port))
        self.assertTrue(problems)

    def test_registry_has_no_service_gateway_proxies_from_elsewhere(self):
        """注册表里这 5 条服务不得再出现别的宿主（防止回退到已退役节点）。"""
        for up, svc_name in UPSTREAM_TO_SERVICE.items():
            svc = self.services[svc_name]
            self.assertNotIn(svc.get("host"), RETIRED_HOST_NAMES,
                             f"{svc_name} 的宿主是已退役的 {svc.get('host')}")

    # ── 2) 渲染 ↔ BACKENDS（唯一真源） ───────────────────────────────
    def test_rendered_upstreams_equal_backends(self):
        """渲染出的 upstream 块 == BACKENDS 表（不多不少）。"""
        rendered = _upstream_servers(gf.UPSTREAMS)
        self.assertEqual(set(rendered), set(gf.BACKENDS),
                         "渲染出的 upstream 名与 BACKENDS 不一致")
        for name, servers in gf.BACKENDS.items():
            expect = [(ip, port) for _role, ip, port in servers]
            self.assertEqual(rendered.get(name), expect,
                             f"upstream {name} 的 server 行与 BACKENDS 不符")

    # ── 3) 仓内配置 ↔ BACKENDS ────────────────────────────────────────
    def test_repo_config_upstreams_equal_backends(self):
        """仓内 config/fleet-gateway.conf 的 upstream == BACKENDS。"""
        self.assertEqual(set(self.conf_upstreams), set(gf.BACKENDS),
                         "仓内配置的 upstream 名集合与 BACKENDS 不一致")
        for name, servers in gf.BACKENDS.items():
            expect = [(ip, port) for _role, ip, port in servers]
            self.assertEqual(self.conf_upstreams.get(name), expect,
                             f"仓内配置 upstream {name} 与 BACKENDS 不符")

    def test_repo_config_has_no_retired_backend(self):
        """仓内配置不得再把后端指向已退役/不可服务的 IP 或节点名。"""
        for name, servers in self.conf_upstreams.items():
            for ip, _port in servers:
                self.assertNotIn(ip, RETIRED_BACKEND_IPS,
                                 f"upstream {name} 仍指向已退役后端 {ip}")
        for host in RETIRED_HOST_NAMES:
            self.assertNotIn("Host %s%s" % (host, TAILNET_SUFFIX), self.conf,
                             "仓内配置里仍有指向已退役节点的 Host 头")

    def test_repo_config_has_no_dead_backup(self):
        """没有可用备用 ⇒ upstream 里不许有 backup 行（挂死备只是错觉）。"""
        self.assertNotIn("backup;", self.conf,
                         "仓内配置仍有 backup 行，但 BACKENDS 表里没有任何可服务的备用")

    def test_repo_config_host_headers_use_backend_node_fqdn(self):
        """所有 Host 头必须是后端节点的 MagicDNS 名（serve 按 Host 路由）。"""
        hosts = set(re.findall(r"proxy_set_header Host ([^;]+);", self.conf))
        self.assertTrue(hosts, "仓内配置里没找到任何 Host 头")
        expect = "%s%s" % (gf.HUB_HOST, TAILNET_SUFFIX)
        for h in hosts:
            self.assertEqual(h, expect,
                             f"Host 头 {h} 不是后端节点的 MagicDNS 名 {expect} ⇒ serve 会 404")

    # ── 4) 幂等：仓内配置已经是收敛形态 ──────────────────────────────
    def test_repo_config_is_converged(self):
        """render(仓内配置) == 仓内配置 ⇒ 部署脚本与工具不会互相打架。"""
        self.assertEqual(gf.render(self.conf), self.conf,
                         "仓内配置不是收敛形态（render 后有差异）⇒ 部署与收敛会互相覆盖")


if __name__ == "__main__":
    unittest.main()
