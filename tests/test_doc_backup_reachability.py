"""doc-backup 可达性回归测试（P2 改由 unit-mac-04 侧常驻隧道后）。

## 背景（2026-12-17 属主裁定 P2）

doc-backup 后端在 infer-01（100.68.80.44:18500）；svc:doc-backup 由 unit-mac-04 的
tailscale serve 代理到 127.0.0.1:18500。原先 127.0.0.1:18500 由 MBP 上的
`ssh -R` 反向隧道进程提供（会话级，MBP 登录会话一断就没了），2026-12-17 改为
**unit-mac-04 用户域 LaunchAgent `com.fleetops.doc-backup-tunnel` 常驻 `ssh -L`**：
  ssh -N -o ExitOnForwardFailure=yes -i ~/.ssh/id_ed25519_standby
      -L 127.0.0.1:18500:100.68.80.44:18500 xiamingxing@100.68.80.44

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
TUNNEL_TMPL = REPO / "hosts" / "unit-mac-04" / "launchd" / "com.fleetops.doc-backup-tunnel.plist.tmpl"
OLD_TMPL = REPO / "hosts" / "infer-01" / "launchd" / "com.fleetops.doc-backup-tunnel.plist.tmpl"
REGISTRY = REPO / "config" / "tailscale-service-registry.toml"

LIVE = os.environ.get("FLEETOPS_LIVE_DOC_BACKUP") == "1"
LIVE_REASON = "需 FLEETOPS_LIVE_DOC_BACKUP=1（真实网络探测，CI 默认跳过）"


def _http_ok(url: str, timeout: float = 10.0) -> int:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=timeout) as resp:
        return resp.status


class DocBackupTunnelContractTest(unittest.TestCase):
    """契约：隧道方向与关键参数写死在 mac-04 侧模板里，不得回退为 MBP ssh -R。"""

    def test_mac04_launchagent_template_exists_and_is_resident(self):
        self.assertTrue(TUNNEL_TMPL.exists(), f"缺少 mac-04 隧道模板: {TUNNEL_TMPL}")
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
        # 常驻语义
        self.assertIn("<key>KeepAlive</key>", text)
        self.assertIn("<key>RunAtLoad</key>", text)
        self.assertIn("<string>com.fleetops.doc-backup-tunnel</string>", text)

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
        self.assertEqual(s.get("host"), "unit-mac-04")
        self.assertEqual(s.get("local_port"), 18500)
        self.assertEqual(s.get("serve_target"), "http://127.0.0.1:18500")
        self.assertEqual(s.get("health_path"), "/")
        self.assertEqual(s.get("vip"), "svc:doc-backup")
        self.assertEqual(s.get("expose"), "serve")


@unittest.skipUnless(LIVE, LIVE_REASON)
class DocBackupReachabilityLiveTest(unittest.TestCase):
    """真实可达性（opt-in）：VIP 与 mac-04 回环 18500 都要 200，且 18500 由 ssh 隧道监听。"""

    def test_vip_doc_backup_http_200(self):
        code = _http_ok("http://doc-backup.starling-lungfish.ts.net/")
        self.assertEqual(code, 200)

    def test_mac04_loopback_18500_200_and_listener_is_ssh_tunnel(self):
        cmd = (
            "curl -s -o /dev/null -w '%{http_code}' --noproxy '*' --max-time 8 "
            "http://127.0.0.1:18500/ ; echo ; "
            "lsof -nP -iTCP:18500 -sTCP:LISTEN 2>/dev/null | awk 'NR==2{print $1}'"
        )
        p = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "unit-mac-04", cmd],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(p.returncode, 0, f"ssh 探测失败: {p.stderr.strip()[:200]}")
        lines = [l.strip() for l in p.stdout.splitlines() if l.strip()]
        self.assertGreaterEqual(len(lines), 2, f"探测输出异常: {p.stdout!r}")
        code, comm = lines[0], lines[1]
        self.assertEqual(code, "200", f"mac-04 回环 18500 非 200: {code}")
        self.assertEqual(comm, "ssh",
                         f"18500 的监听进程应为常驻 ssh -L 隧道（got {comm!r}），不是 sshd 会话级转发")


if __name__ == "__main__":
    unittest.main()
