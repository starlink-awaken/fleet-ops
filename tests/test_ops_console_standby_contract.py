"""unit-mac-04 · ops-console 备用实例（standby）的部署契约。

## 为什么要有这条契约

2026-12-22 创造者决定：把 unit-mac-04 重新设为网关 upstream ops_console_be 的
**备用后端**。这是"备用位空缺"（2026-12-21 从网关视角实测该机六端口全无监听）
之后的第一次落地 —— 之前挂 backup 只会维持"有备用"的错觉。

备用位最容易出的错（每一条都对应一次实测教训）：
  - backup 行指错地址/端口 ⇒ 备用实例在跑也**接不到流量**（2026-12-21 的形态）；
  - 备用实例绑回环 ⇒ 网关永远探不到（tools/ops_console.py 的 --host 帮助原话：
    "备用机(unit-mac-04)只有绑 tailnet IP 才能做网关主备后端"）；
  - 备用实例改走"回环 + tailscale serve" ⇒ 网关 failover 时发过去的是**主**节点
    的 Host 头，而 serve 按 Host 路由 ⇒ 备用机被判成"别的 Host"而 404；
  - 监督机制依赖 console 登录会话 ⇒ 该机 0 个 console 用户时形同虚设
    （2026-12-18 重启复核实测：17 个用户域 LaunchAgent 全部没起来）。

本测试把"备用实例"与**清单 / 部署脚本 / 网关 BACKENDS 表**钉在一起，
任何一处漂移立即变红。
"""
from __future__ import annotations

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

TMPL = (REPO / "hosts" / "unit-mac-04" / "standby"
        / "com.fleetops.ops-console-standby.plist.tmpl")
INSTALLER = REPO / "scripts" / "install_unit_mac04_ops_console_standby.sh"
SUPERVISOR = REPO / "scripts" / "standby_supervisor.sh"
INVENTORY = REPO / "inventory" / "hosts.toml"

LABEL = "com.fleetops.ops-console-standby"
PORT = 18634


def _host(name: str) -> dict:
    data = tomllib.loads(INVENTORY.read_text(encoding="utf-8"))
    for h in data.get("host", []):
        if h.get("access_name") == name or h.get("tailnet_name") == name:
            return h
    raise AssertionError("清单里没有主机 %s" % name)


class OpsConsoleStandbyContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plist = plistlib.loads(
            TMPL.read_text(encoding="utf-8").replace("__HOME__", "/Users/xiamingxing").encode()
        )
        cls.args = cls.plist["ProgramArguments"]
        cls.mac04 = _host("unit-mac-04")

    # ── 1) 模板本身 ──────────────────────────────────────────────────
    def test_template_is_valid_and_labeled(self):
        self.assertEqual(self.plist["Label"], LABEL)
        self.assertTrue(self.plist.get("RunAtLoad"))
        self.assertTrue(self.plist.get("KeepAlive"))
        for key in ("StandardOutPath", "StandardErrorPath"):
            self.assertIn("Library/Logs", self.plist[key])

    def test_runs_the_repo_app_with_system_python(self):
        self.assertTrue(self.args[0].endswith("python3"),
                        "应用解释器应为系统 python3：%s" % self.args[0])
        self.assertTrue(self.args[1].endswith("/tools/ops_console.py"),
                        "必须跑仓内真源应用 tools/ops_console.py：%s" % self.args[1])

    def test_template_declares_run_as_user_for_system_domain(self):
        """系统域 LaunchDaemon 必须声明 UserName/GroupName。

        不声明 ⇒ 作业以 **root** 跑 ⇒ HOME 落到 /var/root
        ⇒ 应用的状态目录与访问台账都写进 root 家目录（台账与证据会散落）。
        （用户域安装路径由 scripts/install_unit_mac04_ops_console_standby.sh 剥掉这两个键。）
        """
        self.assertEqual(self.plist.get("UserName"), "__USER__",
                         "模板必须声明 UserName 占位符（系统域否则以 root 运行）")
        self.assertEqual(self.plist.get("GroupName"), "__GROUP__",
                         "模板必须声明 GroupName 占位符")

    # ── 2) 绑定形态：必须是 tailnet IP，且**不能**是回环 ────────────
    def test_binds_tailnet_ip_not_loopback(self):
        host = self.args[self.args.index("--host") + 1]
        self.assertNotIn(host, ("127.0.0.1", "0.0.0.0", "localhost"),
                         "备用实例绑回环 ⇒ 网关探不到（ops_console.py --host 帮助明写）")
        self.assertEqual(host, self.mac04["tailnet_ip"],
                         "绑定地址与清单里 unit-mac-04 的 tailnet_ip 不一致")

    def test_port_matches_registry(self):
        port = int(self.args[self.args.index("--port") + 1])
        self.assertEqual(port, PORT)

    # ── 3) 与网关 BACKENDS 表一致（死备进不来的仓库级保证）─────────
    def test_backup_row_in_gateway_table_matches(self):
        backups = [
            (name, ip, port)
            for name, servers in gf.BACKENDS.items()
            for role, ip, port in servers if role == "backup"
        ]
        self.assertTrue(backups, "BACKENDS 里没有 backup 行")
        ops_backups = [b for b in backups if b[0] == "ops_console_be"]
        self.assertEqual(len(ops_backups), 1,
                         "ops_console_be 的 backup 行应恰好一条")
        name, ip, port = ops_backups[0]
        self.assertEqual(ip, gf.STB)
        self.assertEqual(ip, self.mac04["tailnet_ip"])
        self.assertEqual(port, PORT)
        self.assertEqual(self.args[self.args.index("--host") + 1], ip)
        self.assertEqual(int(self.args[self.args.index("--port") + 1]), port)

    # ── 4) 监督机制与部署脚本不得与契约漂移 ──────────────────────────
    def test_supervisor_uses_same_app_port_and_ip(self):
        text = SUPERVISOR.read_text(encoding="utf-8")
        self.assertIn("ops-console|tools/ops_console.py|%d" % PORT, text)
        self.assertIn(self.mac04["tailnet_ip"], text)
        self.assertIn("nohup", text, "监督脚本必须能把实例拉起来")

    def test_installer_targets_same_label_and_template(self):
        text = INSTALLER.read_text(encoding="utf-8")
        self.assertIn('LABEL="%s"' % LABEL, text)
        self.assertIn('PORT="%d"' % PORT, text)
        self.assertIn('BIND_IP="%s"' % self.mac04["tailnet_ip"], text)
        self.assertIn("com.fleetops.ops-console-standby.plist.tmpl", text)

    def test_supervisor_does_not_use_user_launchagent(self):
        """监督必须不依赖 console 登录会话（该机 0 个 console 用户）。

        仓库内唯一允许的例外是系统域 LaunchDaemon（需 root），
        而 cron 监督是**无 root** 前提下唯一可用的路径。"""
        text = SUPERVISOR.read_text(encoding="utf-8")
        self.assertNotIn("launchctl bootstrap gui/", text)
        self.assertNotIn("launchctl load", text)


if __name__ == "__main__":
    unittest.main()
