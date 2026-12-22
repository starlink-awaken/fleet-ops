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

import ast
import pathlib
import plistlib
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

# 已退役、**不得再作为 upstream 后端出现**的 IP（2026-12-21 实测）
#   unit-mac-03 (100.93.88.38)：六旧实例 2026-12-18 已退役
# ⚠ unit-mac-04 (100.106.3.109) **不再属于这一类**：2026-12-22 起它是
#   ops-console(18634) 的**活着的备用实例**（实测在监听、网关视角 200）。
RETIRED_BACKEND_IPS = ("100.93.88.38",)

# 注册表里这 5 条服务的**权威宿主**不得是这些节点
#   （unit-mac-04 只是备用实例，**不是**权威宿主 ⇒ 注册表不能写它）
RETIRED_HOST_NAMES = ("unit-mac-03", "unit-mac-04")

# 备用实例的部署契约（模板）：backup 行必须与它一致，见 test_backup_row_matches_standby_deployment
STANDBY_TMPL = (REPO / "hosts" / "unit-mac-04" / "standby"
                / "com.fleetops.ops-console-standby.plist.tmpl")

# 网关只读就绪自检（独立部署到网关的免认证核验通道）
READINESS_SCRIPT = REPO / "deploy" / "net01" / "gateway_readiness.py"

# readiness 的后端名 ↔ upstream 名（一个 upstream 可有主/备两个探针）
READINESS_TO_UPSTREAM = {
    "hawkui": "hawkui_be",
    "world-observatory": "observatory_be",
    "ops-console": "ops_console_be",
    "ops-console-standby": "ops_console_be",
    "services-api": "services_api_be",
    "services-api-standby": "services_api_be",
    "fleet-hub": "fleet_hub_be",
    "fleet-hub-standby": "fleet_hub_be",
}


def _readiness_targets() -> list:
    """静态抽出 gateway_readiness.py 的 TARGETS（不执行该脚本）。

    用 ast 而不是 import: 该脚本要**独立部署**到网关、不带仓内代码
    ⇒ 运行时没法 import BACKENDS ⇒ 漂移只能在**契约测试**这一层兜住。
    """
    tree = ast.parse(READINESS_SCRIPT.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                getattr(t, "id", "") == "TARGETS" for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError("gateway_readiness.py 里找不到 TARGETS")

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

    def test_repo_config_backup_rows_match_backends(self):
        """仓内配置的 backup 行 == BACKENDS 表里的 backup 行（一一对应，不多不少）。

        口径变更（2026-12-22）：此前是"一条 backup 行都不许有"
        （那时 unit-mac-04 的备用实例不可服务，挂死备只是维持"有备用"的错觉）。
        现在该实例**实测能服务** ⇒ 允许 backup 行；
        **不变**的是"死备进不来"这条铁律：backup 行只能来自 BACKENDS 表，
        且必须与备用实例的部署契约一致（见下一条）。"""
        conf_backups = []
        for m in re.finditer(r"^upstream (\w+) \{(.*?)^\}", self.conf, re.S | re.M):
            for line in m.group(2).splitlines():
                line = line.strip()
                if line.startswith("server ") and "backup;" in line:
                    ip, port = line.split()[1].rsplit(":", 1)
                    conf_backups.append((m.group(1), ip, int(port)))
        table_backups = [
            (name, ip, port)
            for name, servers in gf.BACKENDS.items()
            for role, ip, port in servers if role == "backup"
        ]
        self.assertEqual(sorted(conf_backups), sorted(table_backups),
                         "仓内配置的 backup 行与 BACKENDS 表不一致（死备或漏备）")

    def test_backup_row_matches_standby_deployment(self):
        """BACKENDS 的 backup 行必须与备用实例的部署契约一致（地址/端口/标签）。

        这是"死备进不来"的**仓库级**保证：backup 行指错地址或端口，
        备用实例在跑也接不到流量 —— 而这正是 2026-12-21 之前的故障形态。"""
        backups = [
            (name, ip, port)
            for name, servers in gf.BACKENDS.items()
            for role, ip, port in servers if role == "backup"
        ]
        self.assertTrue(backups, "BACKENDS 里没有任何 backup 行")
        parsed = plistlib.loads(
            STANDBY_TMPL.read_text(encoding="utf-8")
            .replace("__HOME__", "/Users/xiamingxing").encode()
        )
        self.assertEqual(parsed["Label"], "com.fleetops.ops-console-standby")
        args = parsed["ProgramArguments"]
        # ⚠ 这个模板只覆盖 ops-console；其余备用实例由 scripts/standby_supervisor.sh
        #   的服务表管（见 tests/test_standby_contract.py 的双向契约）。
        ops_backups = [b for b in backups if b[0] == "ops_console_be"]
        self.assertEqual(len(ops_backups), 1,
                         "ops_console_be 的 backup 行应恰好一条")
        for _name, ip, port in ops_backups:
            self.assertEqual(args[args.index("--host") + 1], ip,
                             "backup 行的 IP 与备用实例绑定的地址不一致")
            self.assertEqual(args[args.index("--port") + 1], str(port),
                             "backup 行的端口与备用实例监听的端口不一致")
        # 所有 backup 行都必须落在备用机上（不能指到别的机器）
        for _name, ip, _port in backups:
            self.assertEqual(ip, gf.STB, "backup 行不在备用机上")

    def test_repo_config_host_headers_use_backend_node_fqdn(self):
        """所有 Host 头必须是**主**后端节点的 MagicDNS 名（serve 按 Host 路由）。

        ⚠ 备用实例不受这条约束：它绑的是自己的 tailnet IP（不经 tailscale serve）
        ⇒ 网关 failover 时发过去的 Host 头仍是主节点名，它照答不误（实测任意 Host 均 200）。
        若哪天把备用实例改成"回环 + serve"，这条就会开始打脸。"""
        hosts = set(re.findall(r"proxy_set_header Host ([^;]+);", self.conf))
        self.assertTrue(hosts, "仓内配置里没找到任何 Host 头")
        expect = "%s%s" % (gf.HUB_HOST, TAILNET_SUFFIX)
        for h in hosts:
            self.assertEqual(h, expect,
                             f"Host 头 {h} 不是后端节点的 MagicDNS 名 {expect} ⇒ serve 会 404")

    # ── 3b) 网关只读就绪通道的探针表 ↔ BACKENDS（双向）──────────────
    def test_readiness_targets_match_backends(self):
        """readiness 的探针表必须与 BACKENDS **双向**一致。

        为什么要这条：deploy/net01/gateway_readiness.py 是独立部署到网关的
        免认证核验通道，它自己那份 TARGETS 是**手写**的 ⇒ 天然会漂。
        2026-12-22 之前它只探 5 个主后端 ⇒ 网关挂了备用位，复核方看到的
        仍然是「5/5 全通」⇒ **看不出已经失去故障转移能力**。

        - 漏探针 ⇒ 复核方看不到那个后端（备用位就是这种漏法）；
        - 多探针 ⇒ 探一个已退役的后端（2026-12-21 就是这么超时 25s 的）。
        """
        rows = []
        for entry in _readiness_targets():
            self.assertEqual(len(entry), 4, "TARGETS 每项应是 (名称, 角色, URL, Host)")
            name, role, url, host = entry
            m = re.match(r"http://([0-9.]+):(\d+)", url or "")
            self.assertIsNotNone(m, "readiness 的 URL 形态不对：%s" % url)
            rows.append((name, role, m.group(1), int(m.group(2)), host))

        # 1) 每个探针都必须对应 BACKENDS 里真实存在的 (角色, IP, 端口)
        for name, role, ip, port, _host in rows:
            upstream = READINESS_TO_UPSTREAM.get(name)
            self.assertIsNotNone(upstream, "readiness 的 %s 没登记对应的 upstream" % name)
            self.assertIn((role, ip, port), gf.BACKENDS[upstream],
                          "readiness 的 %s（%s %s:%s）不在 BACKENDS[%s] 里"
                          % (name, role, ip, port, upstream))

        # 2) BACKENDS 里每个后端都必须有探针（漏了就等于对复核方隐藏）
        covered = {(role, ip, port) for _n, role, ip, port, _h in rows}
        for upstream, servers in gf.BACKENDS.items():
            for role, ip, port in servers:
                self.assertIn((role, ip, port), covered,
                              "BACKENDS[%s] 的 %s %s:%s 在 readiness 里没有探针"
                              % (upstream, role, ip, port))

        # 3) 探针名不许重复
        names = [r[0] for r in rows]
        self.assertEqual(len(names), len(set(names)), "readiness 的后端名重复")

        # 4) Host 头必须是**该后端所在节点**的 FQDN
        role_host = {"primary": gf.HUB_HOST, "backup": gf.STB_HOST}
        for name, role, _ip, _port, host in rows:
            self.assertEqual(host, "%s%s" % (role_host[role], TAILNET_SUFFIX),
                             "readiness 的 %s 的 Host 头不是它所在节点的 FQDN" % name)

    # ── 4) 幂等：仓内配置已经是收敛形态 ──────────────────────────────
    def test_repo_config_is_converged(self):
        """render(仓内配置) == 仓内配置 ⇒ 部署脚本与工具不会互相打架。"""
        self.assertEqual(gf.render(self.conf), self.conf,
                         "仓内配置不是收敛形态（render 后有差异）⇒ 部署与收敛会互相覆盖")


if __name__ == "__main__":
    unittest.main()
