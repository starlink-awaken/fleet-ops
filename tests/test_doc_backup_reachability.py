"""doc-backup 可达性回归测试（P2 改由 unit-mac-04 侧常驻隧道后）。

## 背景（2026-12-17 属主裁定 P2；同日再迁系统域）

doc-backup 后端在 infer-01（100.68.80.44:18500）；svc:doc-backup 由 unit-mac-04 的
tailscale serve 代理到 127.0.0.1:18500。原先 127.0.0.1:18500 由 MBP 上的
`ssh -R` 反向隧道进程提供（会话级，MBP 登录会话一断就没了），2026-12-17 改为
**unit-mac-04 侧常驻隧道**：

  1) 第一版：用户域 LaunchAgent（gui/501）—— 依赖 console 登录会话，重启无人登录时不会起；
  2) **终态（2026-12-17 二次裁定）**：系统域 LaunchDaemon
     `/Library/LaunchDaemons/com.fleetops.doc-backup-tunnel.plist`
     （模板 `hosts/unit-mac-04/launchd-daemon/com.fleetops.doc-backup-tunnel.plist.tmpl`，
     UserName=xiamingxing，RunAtLoad+KeepAlive，ssh -L 127.0.0.1:18500:100.68.80.44:18500）
     ⇒ 开机无人登录即自启。

本测试分两层：
  1. 契约测试（任何环境都跑）：模板/注册表/退役方向不被改回去；
  2. 可达性探测（需 FLEETOPS_LIVE_DOC_BACKUP=1）：真打 VIP 与 mac-04 回环 18500。
"""
from __future__ import annotations

import os
import pathlib
import subprocess
import tomllib
import unittest
import urllib.request

REPO = pathlib.Path(__file__).resolve().parent.parent
TUNNEL_TMPL = REPO / "hosts" / "unit-mac-04" / "launchd-daemon" / "com.fleetops.doc-backup-tunnel.plist.tmpl"
OLD_AGENT_TMPL = REPO / "hosts" / "unit-mac-04" / "launchd" / "com.fleetops.doc-backup-tunnel.plist.tmpl"
OLD_TMPL = REPO / "hosts" / "infer-01" / "launchd" / "com.fleetops.doc-backup-tunnel.plist.tmpl"
REGISTRY = REPO / "config" / "tailscale-service-registry.toml"

LIVE = os.environ.get("FLEETOPS_LIVE_DOC_BACKUP") == "1"
LIVE_REASON = "需 FLEETOPS_LIVE_DOC_BACKUP=1（真实网络探测，CI 默认跳过）"


def _http_ok(url: str, timeout: float = 10.0) -> int:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=timeout) as resp:
        return resp.status


class DocBackupTunnelContractTest(unittest.TestCase):
    """契约：隧道是系统域 LaunchDaemon（开机无人登录即自启），不得回退为 MBP ssh -R。"""

    def test_mac04_daemon_template_exists_and_is_resident(self):
        self.assertTrue(TUNNEL_TMPL.exists(), f"缺少 mac-04 系统域隧道模板: {TUNNEL_TMPL}")
        text = TUNNEL_TMPL.read_text(encoding="utf-8")
        # 转发方向：本机 -L 127.0.0.1:18500 -> infer-01 18500（不是 -R）
        self.assertIn("<string>-L</string>", text)
        self.assertNotIn("<string>-R</string>", text)
        self.assertIn("<string>127.0.0.1:18500:100.68.80.44:18500</string>", text)
        # 认证身份与严格 host key 校验（2026-12-17 修过 known_hosts 过期条目）
        self.assertIn("id_ed25519_standby", text)
        self.assertIn("StrictHostKeyChecking=yes", text)
        self.assertIn("IdentitiesOnly=yes", text)
        self.assertIn("ExitOnForwardFailure=yes", text)
        # 系统域 LaunchDaemon 必需：显式 UserName + 绝对 known_hosts + HOME
        # （LaunchDaemon 无登录会话上下文，不能依赖 ~ 展开或用户 env）
        self.assertIn("<key>UserName</key>", text)
        self.assertIn("UserKnownHostsFile=__HOME__/.ssh/known_hosts", text)
        self.assertIn("<key>HOME</key>", text)
        # 常驻语义
        self.assertIn("<key>KeepAlive</key>", text)
        self.assertIn("<key>RunAtLoad</key>", text)
        self.assertIn("<string>com.fleetops.doc-backup-tunnel</string>", text)

    def test_user_agent_template_removed(self):
        self.assertFalse(OLD_AGENT_TMPL.exists(),
                         "用户域 LaunchAgent 模板应已迁到 launchd-daemon/（否则又会装出依赖登录会话的 Agent）")
        self.assertEqual(list((REPO / "hosts" / "unit-mac-04" / "launchd").glob("*")) if (REPO / "hosts" / "unit-mac-04" / "launchd").exists() else [], [],
                         "hosts/unit-mac-04/launchd/ 下不应再留隧道模板")
        self.assertTrue((REPO / "scripts" / "install_unit_mac04_doc_backup_tunnel.sh").exists(),
                        "缺少系统 daemon 安装脚本 scripts/install_unit_mac04_doc_backup_tunnel.sh")

    def test_infer01_reverse_tunnel_template_retired(self):
        self.assertFalse(OLD_TMPL.exists(),
                         "MBP 侧反向隧道模板应已退役（2026-12-17 P2），否则 sync_infer01 会把它装回来")
        leftovers = sorted(p.name for p in (REPO / "hosts" / "infer-01" / "launchd").glob("*tunnel*"))
        self.assertEqual(leftovers, [], f"infer-01 launchd 目录不应再有 tunnel 模板: {leftovers}")

    def test_registry_doc_backup_points_at_local_tunnel(self):
        svcs = {s["name"]: s for s in
                tomllib.loads(REGISTRY.read_text(encoding="utf-8"))["service"]}
        s = svcs.get("doc-backup")
        self.assertIsNotNone(s, "注册表缺少 doc-backup 条目")
        # 2026-12-21：隧道归属随迁移改到 fleet-svc-b。
        # 2026-12-22：再迁 unit-ops-01（属主裁定，追加式）——ops-01 上
        # systemd doc-backup-tunnel.service 提供 127.0.0.1:18500（实测 active/enabled
        # 且 LISTEN）；fleet-svc-b 侧 tunnel 已 stop+disable、serve 已 clear。
        # 注册表是唯一权威，本契约只钉住"当前归属 + 端口形态"，不绑定具体主机名以外的历史。
        self.assertEqual(s.get("host"), "unit-ops-01")
        self.assertEqual(s.get("local_port"), 18500)
        self.assertEqual(s.get("serve_target"), "http://127.0.0.1:18500")
        self.assertEqual(s.get("health_path"), "/")
        self.assertEqual(s.get("vip"), "svc:doc-backup")
        self.assertEqual(s.get("expose"), "serve")


@unittest.skipUnless(LIVE, LIVE_REASON)
class DocBackupReachabilityLiveTest(unittest.TestCase):
    """真实可达性（opt-in）：VIP 与 mac-04 回环 18500 都要 200，且 18500 由系统域 ssh 隧道监听。"""

    def test_vip_doc_backup_http_200(self):
        code = _http_ok("http://doc-backup.starling-lungfish.ts.net/")
        self.assertEqual(code, 200)

    def test_mac04_loopback_18500_200_and_system_domain_tunnel(self):
        cmd = (
            "curl -s -o /dev/null -w '%{http_code}' --noproxy '*' --max-time 8 "
            "http://127.0.0.1:18500/ ; echo ; "
            "lsof -nP -iTCP:18500 -sTCP:LISTEN 2>/dev/null | awk 'NR==2{print $1}' ; "
            "launchctl print system/com.fleetops.doc-backup-tunnel 2>/dev/null "
            "| grep -m1 'state =' | sed 's/^[[:space:]]*//'"
        )
        p = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "unit-mac-04", cmd],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(p.returncode, 0, f"ssh 探测失败: {p.stderr.strip()[:200]}")
        lines = [l.strip() for l in p.stdout.splitlines() if l.strip()]
        self.assertGreaterEqual(len(lines), 3, f"探测输出异常: {p.stdout!r}")
        code, comm, state = lines[0], lines[1], lines[2]
        self.assertEqual(code, "200", f"mac-04 回环 18500 非 200: {code}")
        self.assertEqual(comm, "ssh",
                         f"18500 的监听进程应为系统域常驻 ssh -L 隧道（got {comm!r}）")
        self.assertEqual(state, "state = running",
                         f"系统域 LaunchDaemon 未运行: {state!r}")


if __name__ == "__main__":
    unittest.main()
