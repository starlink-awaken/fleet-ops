"""unit-mac-04 **备用实例集合**（standby fleet）的仓库级契约。

## 这条契约钉住什么
2026-12-22：把 unit-mac-04 从「只有 ops-console 一个备用位」扩到三个
（ops-console 18634 / services-api 18636 / fleet-hub 18637），
并给网关的 services_api_be、fleet_hub_be 各挂一条 backup 行。

备用位最容易出的错（每一条都对应一次实测教训）：
  - backup 行指错地址/端口 ⇒ 备用实例在跑也**接不到流量**；
  - 备用实例绑回环 ⇒ 网关永远探不到；
  - 备用实例走「回环 + tailscale serve」⇒ 网关 failover 时发过去的是**主**节点的
    Host 头，而 serve 按 Host 路由 ⇒ 备用机被判成「别的 Host」而 404；
  - 挂了**有写路径**的服务做备用 ⇒ 主备切换后写操作落到另一台机 ⇒ 数据面分歧；
  - 监督只覆盖了一半 ⇒ 加了新备用位却没人拉起它（= 死备）。

本测试把「监督脚本的服务表」与「网关 BACKENDS 的 backup 行」**双向**钉在一起，
并锁死「备用实例必须只读」与「哪两个服务故意不做备用」这两个决定。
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

SUPERVISOR = REPO / "scripts" / "standby_supervisor.sh"
INVENTORY = REPO / "inventory" / "hosts.toml"

# 备用实例 ↔ 应用脚本（脚本相对仓根的路径）
STANDBY_APPS = {
    "ops-console": "tools/ops_console.py",
    "services-api": "tools/services_api.py",
    "fleet-hub": "tools/fleet_hub.py",
}

# 故意**不做**备用的两个端口（理由见类注释与 README）
NOT_STANDBY = ("hawkui_be", "observatory_be")


def _host(name: str) -> dict:
    data = tomllib.loads(INVENTORY.read_text(encoding="utf-8"))
    for h in data.get("host", []):
        if h.get("access_name") == name or h.get("tailnet_name") == name:
            return h
    raise AssertionError("清单里没有主机 %s" % name)


class StandbyFleetContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = SUPERVISOR.read_text(encoding="utf-8")
        cls.mac04 = _host("unit-mac-04")
        m = re.search(r'DEFAULT_SERVICES="([^"]+)"', cls.text)
        assert m, "监督脚本里找不到 DEFAULT_SERVICES"
        cls.table = {}
        for entry in m.group(1).split(";"):
            parts = entry.split("|")
            name, rel, port = parts[0], parts[1], parts[2]
            envs = parts[3] if len(parts) > 3 else ""
            cls.table[name] = (rel, int(port), envs)

    # ── 1) 监督脚本的服务表 ↔ BACKENDS 的 backup 行（双向）─────────
    def test_supervisor_table_matches_gateway_backup_rows(self):
        """服务表与 backup 行必须**双向**一致。"""
        backup_ports = {
            port for _u, servers in gf.BACKENDS.items()
            for _role, _ip, port in servers if _role == "backup"
        }
        table_ports = {port for _rel, port, _envs in self.table.values()}
        self.assertEqual(table_ports, backup_ports,
                         "监督服务表与网关 backup 行的端口集合不一致")

    def test_every_backup_row_is_supervised_and_readonly(self):
        for upstream, servers in gf.BACKENDS.items():
            for role, ip, port in servers:
                if role != "backup":
                    continue
                self.assertEqual(ip, gf.STB,
                                 "%s 的 backup 不在备用机上" % upstream)
                self.assertIn(port, [p for _r, p, _e in self.table.values()],
                              "%s 的 backup 端口 %d 没人监督" % (upstream, port))

    def test_supervisor_table_apps_exist_and_are_readonly(self):
        """备用实例必须是**只读面**，且应用在仓内真源存在。"""
        for name, rel in STANDBY_APPS.items():
            self.assertIn(name, self.table, "监督服务表里没有 %s" % name)
            self.assertEqual(self.table[name][0], rel)
            src = (REPO / rel).read_text(encoding="utf-8")
            if name == "services-api":
                # services-api **有** do_POST，但写门默认关着（见下面的断言）
                continue
            self.assertNotIn("def do_POST", src,
                             "%s 有写端点 ⇒ 不能当备用后端（会写分歧）" % rel)
            self.assertNotIn("def do_PUT", src,
                             "%s 有写端点 ⇒ 不能当备用后端（会写分歧）" % rel)
            self.assertNotIn("def do_DELETE", src,
                             "%s 有写端点 ⇒ 不能当备用后端（会写分歧）" % rel)
        # services-api 的写门默认关着（--allow-write 才会开）⇒ 备用实例不带它 ⇒ 写不了
        api = (REPO / "tools" / "services_api.py").read_text(encoding="utf-8")
        self.assertIn("ALLOW_WRITE = False", api,
                      "services-api 默认必须无写能力")
        self.assertIn("if not ALLOW_WRITE:", api,
                      "services-api 的 POST 必须先过写门")

    # ── 2) 绑定形态：必须是 tailnet IP ──────────────────────────────
    def test_binds_tailnet_ip(self):
        self.assertIn(gf.STB, self.text,
                      "监督脚本的默认绑定地址应就是备用机的 tailnet IP")
        self.assertEqual(gf.STB, self.mac04["tailnet_ip"])

    # ── 3) 故意不做的两个（决定要钉住，别被顺手改回去）────────────
    def test_hawkui_and_observatory_have_no_backup(self):
        for upstream in NOT_STANDBY:
            roles = [role for role, _ip, _p in gf.BACKENDS[upstream]]
            self.assertNotIn("backup", roles,
                             "%s 不该挂 backup（理由见 README）" % upstream)

    def test_not_standby_ports_absent_from_supervisor(self):
        ports = {3000, 18633}
        for _rel, port, _envs in self.table.values():
            self.assertNotIn(port, ports,
                             "3000(hawkui)/18633(观察台) 不该在备用服务表里")

    # ── 4) fleet-hub 的后端基址必须可改 ────────────────────────────
    def test_fleet_hub_api_base_is_overridable(self):
        """备用机上 services-api 绑的是 tailnet IP ⇒ fleet-hub 不能只认回环。"""
        src = (REPO / "tools" / "fleet_hub.py").read_text(encoding="utf-8")
        self.assertIn("FLEET_HUB_API_BASE", src,
                      "fleet_hub 的 services-api 基址必须可用环境变量覆盖")
        # 监督脚本必须把备用机的 services-api 备用地址喂给它
        envs = self.table["fleet-hub"][2]
        self.assertIn("FLEET_HUB_API_BASE=http://%s:18636" % gf.STB, envs,
                      "fleet-hub 备用实例没指向同机的 services-api 备用地址")
        # 该地址必须正是网关 BACKENDS 里 services_api_be 的 backup 行
        self.assertIn(("backup", gf.STB, 18636), gf.BACKENDS["services_api_be"])

    # ── 5) 监督机制不得依赖 console 登录会话 ──────────────────────
    def test_supervisor_does_not_use_user_launchagent(self):
        self.assertNotIn("launchctl bootstrap gui/", self.text)
        self.assertNotIn("launchctl load", self.text)


if __name__ == "__main__":
    unittest.main()
