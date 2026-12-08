"""hosts/exec-host-01 与 hosts/tencent-sv 配置落账的契约测试。

背景 (2026-12-08 实测事故):
    三条 SOCKS5 隧道原本 Restart=always + RestartSec=1 => 每秒一次 root SSH 登录尝试 =>
    腾讯云「云镜主机安全」判定暴力破解并封禁我们的出口 IP 39.144.78.132(两次 ttl:7260)。
    线上修复用的是 systemd drop-in(退避 30 秒 + 代理去掉「禁用直连降级」的旧参数),
    base unit 本身一个字没改。

    ⇒ 这份测试锁住两个容易被后人「顺手改掉」的事实:
      1) base unit 里的旧参数仍在(那是历史事实, 不许假装已经改过);
      2) 真正生效的是 drop-in, 退避与直连降级都靠 drop-in 落地。
"""
import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
EXEC_HOST = REPO / "hosts" / "exec-host-01"
TENCENT_SV = REPO / "hosts" / "tencent-sv"
DROPINS = EXEC_HOST / "systemd" / "dropins"

TUNNEL_UNITS = (
    "ts-proxy-tunnel-wg-hk.service",
    "ts-proxy-tunnel-sv.service",
    "ts-proxy-tunnel-hk.service",
)
PROXY_UNIT = "ts-controlplane-proxy.service"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class ExecHostProxyUnitContractTests(unittest.TestCase):
    """exec-host-01 的 unit / drop-in 契约。"""

    def test_all_base_units_and_dropins_exist(self):
        for unit in (PROXY_UNIT,) + TUNNEL_UNITS:
            self.assertTrue(
                (EXEC_HOST / "systemd" / unit).is_file(),
                f"缺 base unit: systemd/{unit}",
            )
        self.assertTrue(
            (DROPINS / f"{PROXY_UNIT}.d" / "10-direct-fallback.conf").is_file(),
            "缺代理 drop-in: 10-direct-fallback.conf",
        )
        for unit in TUNNEL_UNITS:
            self.assertTrue(
                (DROPINS / f"{unit}.d" / "10-backoff.conf").is_file(),
                f"缺隧道退避 drop-in: {unit}.d/10-backoff.conf",
            )

    def test_base_proxy_unit_still_carries_the_historical_no_direct_fallback_flag(self):
        """base unit 保留旧参数是历史事实 —— 不许把它当成「已经改过了」。"""
        content = _read(EXEC_HOST / "systemd" / PROXY_UNIT)
        self.assertIn("--no-direct-fallback", content)
        self.assertIn("ts_controlplane_proxy.py", content)

    def test_proxy_dropin_removes_the_no_direct_fallback_flag(self):
        """drop-in 的 ExecStart 才是线上生效的那条, 里面不得再有那个参数。"""
        content = _read(DROPINS / f"{PROXY_UNIT}.d" / "10-direct-fallback.conf")
        self.assertNotIn("--no-direct-fallback", content)
        self.assertRegex(content, r"(?m)^ExecStart=$", "drop-in 必须先用空 ExecStart= 清空旧值")
        self.assertRegex(content, r"(?m)^ExecStart=\S+", "drop-in 必须给出新的 ExecStart")

    def test_proxy_dropin_keeps_three_upstreams_in_priority_order(self):
        """三条 SOCKS 上行必须都在, 且顺序仍是 17893 -> 17891 -> 17892。"""
        content = _read(DROPINS / f"{PROXY_UNIT}.d" / "10-direct-fallback.conf")
        upstreams = re.findall(r"--upstream\s+(\S+)", content)
        self.assertEqual(
            upstreams,
            ["127.0.0.1:17893", "127.0.0.1:17891", "127.0.0.1:17892"],
            "三条 SOCKS 上行的顺序或数量变了",
        )

    def test_tunnel_backoff_dropins_all_set_restart_sec_30(self):
        """三条隧道的退避 drop-in 都必须写 RestartSec=30。"""
        for unit in TUNNEL_UNITS:
            content = _read(DROPINS / f"{unit}.d" / "10-backoff.conf")
            self.assertIn("RestartSec=30", content, f"{unit} 的退避 drop-in 缺 RestartSec=30")
            self.assertRegex(content, r"(?m)^\[Service\]$")

    def test_base_units_keep_the_old_restart_sec_while_dropin_carries_the_new_one(self):
        """base unit 的旧退避值仍在 => 说明退避确实是靠 drop-in 生效的。"""
        expected_old = {
            "ts-proxy-tunnel-sv.service": "RestartSec=1",
            "ts-proxy-tunnel-hk.service": "RestartSec=2",
            "ts-proxy-tunnel-wg-hk.service": "RestartSec=1",
        }
        for unit, old_value in expected_old.items():
            base = _read(EXEC_HOST / "systemd" / unit)
            self.assertIn(old_value, base, f"{unit} 的 base unit 旧退避值变了")
            self.assertIn("Restart=always", base, f"{unit} 必须保留 systemd 的自动恢复")
            dropin = _read(DROPINS / f"{unit}.d" / "10-backoff.conf")
            self.assertIn("RestartSec=30", dropin)
            self.assertNotIn(old_value, dropin, "drop-in 不该再出现 base unit 的旧退避值")

    def test_dropins_do_not_touch_execstart_of_the_tunnels(self):
        """隧道 drop-in 只改退避, 不得顺手改目的地 / 端口 / 密钥路径。"""
        for unit in TUNNEL_UNITS:
            dropin = _read(DROPINS / f"{unit}.d" / "10-backoff.conf")
            directives = "\n".join(
                line for line in dropin.splitlines() if not line.lstrip().startswith("#")
            )
            self.assertNotIn("ExecStart", directives)
            self.assertNotIn("/etc/tailscale-proxy/id_ed25519", directives)
            self.assertNotIn("-D ", directives)


class ExecHostDocumentationTests(unittest.TestCase):
    """README 必须写清「线上生效的是 drop-in」这件事。"""

    def test_readme_states_dropin_is_live_and_base_unit_is_unchanged(self):
        content = _read(EXEC_HOST / "README.md")
        self.assertIn("--no-direct-fallback", content)
        self.assertIn("drop-in", content)
        self.assertIn("⚠ 遗留项", content)
        for port in ("17890", "17891", "17892", "17893"):
            self.assertIn(port, content, f"README 的端口表缺 {port}")

    def test_readme_documents_backup_install_verify_and_rollback(self):
        content = _read(EXEC_HOST / "README.md")
        for needle in ("cp -a", "install -m", "sha256sum", "daemon-reload", "systemctl restart"):
            self.assertIn(needle, content, f"README 的部署命令缺 {needle}")

    def test_install_script_is_idempotent_and_does_not_disable_units(self):
        script = EXEC_HOST / "install.sh"
        self.assertTrue(script.is_file())
        content = _read(script)
        for needle in ("cp -a", "install -m", "daemon-reload", "sha256sum", "is-active"):
            self.assertIn(needle, content, f"install.sh 缺 {needle}")
        for forbidden in ("systemctl disable", "systemctl stop", "rm -f /etc/systemd"):
            self.assertNotIn(forbidden, content, f"install.sh 不得做不可逆动作: {forbidden}")

    def test_install_script_is_executable(self):
        for script in (
            EXEC_HOST / "install.sh",
            TENCENT_SV / "install.sh",
            TENCENT_SV / "bin" / "fleet-ssh-allowlist.sh",
        ):
            self.assertTrue(script.is_file(), f"缺脚本: {script}")
            self.assertTrue(script.stat().st_mode & 0o111, f"脚本不可执行: {script}")


class TencentSvAllowlistContractTests(unittest.TestCase):
    """tencent-sv 侧的解封 + 白名单落账契约。"""

    def test_timer_schedule_matches_the_deployed_one(self):
        content = _read(TENCENT_SV / "systemd" / "fleet-ssh-allowlist.timer")
        self.assertIn("OnUnitActiveSec=5min", content)
        self.assertIn("OnBootSec=2min", content)
        self.assertIn("Persistent=true", content)

    def test_service_is_oneshot_running_the_allowlist_script(self):
        content = _read(TENCENT_SV / "systemd" / "fleet-ssh-allowlist.service")
        self.assertIn("Type=oneshot", content)
        self.assertIn("ExecStart=/usr/local/sbin/fleet-ssh-allowlist.sh", content)

    def test_allowlist_script_pins_the_egress_ip_and_inserts_at_chain_head(self):
        content = _read(TENCENT_SV / "bin" / "fleet-ssh-allowlist.sh")
        self.assertIn('IP="39.144.78.132"', content)
        self.assertIn("YJ-FIREWALL-INPUT", content)
        # 链首插入: -I <chain> 1
        self.assertRegex(content, r'iptables -I "\$chain" 1 ')
        self.assertIn('ensure_accept "$CHAIN"', content)
        self.assertIn('ensure_accept "INPUT"', content)
        # 解封: 删掉针对我们 IP 的 REJECT
        self.assertIn("-j REJECT", content)

    def test_tencent_readme_keeps_the_evidence_chain_and_open_questions(self):
        content = _read(TENCENT_SV / "README.md")
        for needle in ("39.144.78.132", "ttl:7260", "YJ-FIREWALL-INPUT", "⚠ 遗留项"):
            self.assertIn(needle, content, f"tencent-sv README 缺 {needle}")

    def test_tencent_install_script_does_not_disable_existing_units(self):
        content = _read(TENCENT_SV / "install.sh")
        self.assertIn("enable --now fleet-ssh-allowlist.timer", content)
        for forbidden in ("systemctl disable", "systemctl stop", "rm -f /etc/systemd"):
            self.assertNotIn(forbidden, content, f"install.sh 不得做不可逆动作: {forbidden}")


if __name__ == "__main__":
    unittest.main()
