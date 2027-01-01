"""17893 底座从 WireGuard 迁到 Tailscale 的契约测试。

背景 (2026-12-21 实测):
    ts-proxy-tunnel-wg-hk.service 的 WireGuard 底座在单位站**结构上不可用**:
      - exec-host-01 `wg show` 对端 0 B received / 732 KiB sent ⇒ 握手从未完成;
      - 17893 的 SOCKS 监听器**从未 bind 成功**, 而 unit 却报 active(假绿);
    ⇒ 代理宣称的 "RST-immune primary" 上游实际不存在, 全站控制面只剩 17892 一条腿。

    2026-12-21 17:0x–17:5x 底座迁到 Tailscale:
      - tailnet ACL 放通 tag:hv -> 100.102.71.17:22(节点可见性严格跟随 ACL,
        没有放行关系就互相看不见 => 这条规则同时解决「可见」与「可达」);
      - SSH 目标从 WireGuard 地址 10.200.77.1 改为 tailnet IP 100.102.71.17;
      - 依赖从 wg-quick@wg-tsproxy.service 改为 tailscaled.service;
      - 实测: tailscale ping via 143.203.52.36:41641 ~166 ms, TCP 22 open,
        经 17893 访问 Tailscale 控制面 http=302, 17893 恢复 LISTEN。

    这份测试锁住三件容易被后人「顺手改回去」的事:
      1) 底座目标必须是 tailnet IP, 不许退回 WireGuard 地址;
      2) SSH/端口/密钥/keepalive 阈值这些**与底座无关**的参数不许被动;
      3) 迁移的理由必须留在 unit 里(后人看不出为什么不能退回 WG)。
"""
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
EXEC_HOST = REPO / "hosts" / "exec-host-01"
UNIT = EXEC_HOST / "systemd" / "ts-proxy-tunnel-wg-hk.service"
BACKOFF = EXEC_HOST / "systemd" / "dropins" / "ts-proxy-tunnel-wg-hk.service.d" / "10-backoff.conf"
PROXY_DROPIN = (
    EXEC_HOST / "systemd" / "dropins" / "ts-controlplane-proxy.service.d" / "10-direct-fallback.conf"
)

# Tailscale 底座的目标: cloud-vps-02 (hk-vm) 的 tailnet IP
TS_TARGET = "root@100.102.71.17"
# 已退役的 WireGuard 底座目标(hk-vm 的 wg-tsproxy 地址)
WG_TARGET = "root@10.200.77.1"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _exec_start(content: str) -> str:
    m = re.search(r"(?m)^ExecStart=(.*)$", content)
    assert m, "unit 里必须有 ExecStart"
    return m.group(1)


class TailscaleUnderlayContractTests(unittest.TestCase):
    """17893 底座已迁到 Tailscale —— 契约不许被悄悄退回。"""

    def test_unit_and_dropin_exist(self):
        self.assertTrue(UNIT.is_file(), f"缺 unit: {UNIT}")
        self.assertTrue(BACKOFF.is_file(), f"缺退避 drop-in: {BACKOFF}")

    def test_underlay_target_is_the_tailnet_ip(self):
        """底座目标必须是 cloud-vps-02 的 tailnet IP, 不得退回 WireGuard 地址。"""
        cmd = _exec_start(_read(UNIT))
        self.assertIn(TS_TARGET, cmd)
        self.assertNotIn(WG_TARGET, cmd, "底座不得退回 WireGuard 地址 10.200.77.1")

    def test_unit_no_longer_depends_on_the_wireguard_unit(self):
        content = _read(UNIT)
        for line in content.splitlines():
            if line.startswith(("After=", "Wants=")):
                self.assertNotIn(
                    "wg-quick@wg-tsproxy.service",
                    line,
                    f"底座已迁 Tailscale, 依赖里不该还有 wg-quick: {line}",
                )
                self.assertIn("tailscaled.service", line)

    def test_transport_invariant_parameters_are_untouched(self):
        """端口 / 密钥 / keepalive / 自动恢复这些与底座无关, 不许被动。"""
        cmd = _exec_start(_read(UNIT))
        for needle in (
            "-D 127.0.0.1:17893",
            "-i /etc/tailscale-proxy/id_ed25519",
            "-o ExitOnForwardFailure=yes",
            "-o ServerAliveInterval=30",
            "-o ServerAliveCountMax=6",
            "-o TCPKeepAlive=yes",
            "-o BatchMode=yes",
            "-o StrictHostKeyChecking=accept-new",
        ):
            self.assertIn(needle, cmd, f"ExecStart 丢了 {needle}")
        content = _read(UNIT)
        self.assertIn("Restart=always", content)
        self.assertIn("RestartSec=1", content, "base unit 的旧退避值是历史事实, 不许动")

    def test_description_names_the_new_underlay(self):
        content = _read(UNIT)
        description = re.search(r"(?m)^Description=(.*)$", content).group(1)
        self.assertIn("Tailscale", description)
        self.assertNotIn("WireGuard UDP underlay", description)

    def test_migration_rationale_is_documented_in_the_unit(self):
        """为什么不能退回 WireGuard —— 依据必须留在 unit 里。"""
        content = _read(UNIT)
        for needle in ("18.68", "RTO", "PCP", "PortMapping", "roaming"):
            self.assertIn(needle, content, f"unit 里必须记下依据: {needle}")

    def test_backoff_dropin_still_carries_restart_sec_30_and_keeps_execstart(self):
        """退避仍由 drop-in 承担(30 秒), 且 drop-in 不得改 ExecStart。"""
        content = _read(BACKOFF)
        self.assertIn("RestartSec=30", content)
        self.assertNotIn("RestartSec=1", content)
        # 只看有效指令行(注释里提到 ExecStart 是说明文, 不是指令)
        directives = [
            line.strip()
            for line in content.splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        self.assertFalse(
            [d for d in directives if d.startswith("ExecStart")],
            "drop-in 不该改 ExecStart",
        )

    def test_proxy_upstream_priority_still_leads_with_17893(self):
        """17893 仍是第一条上行(迁底座不改优先级), 代理仍按 17893->17891->17892 容灾。"""
        content = _read(PROXY_DROPIN)
        self.assertIn("127.0.0.1:17893", content)
        positions = [content.index(p) for p in ("127.0.0.1:17893", "127.0.0.1:17891", "127.0.0.1:17892")]
        self.assertEqual(positions, sorted(positions), "上游顺序必须是 17893 -> 17891 -> 17892")


if __name__ == "__main__":
    unittest.main()