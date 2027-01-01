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
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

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

    def test_install_script_tracks_proxy_python_source(self):
        content = _read(EXEC_HOST / "install.sh")
        self.assertIn("tools/ts_controlplane_proxy.py", content)
        self.assertIn("/usr/local/bin/ts_controlplane_proxy.py", content)
        self.assertIn("install_one \"$PROXY_SRC\" \"$PROXY_DEST\" 0755", content)

    def test_base_proxy_unit_still_carries_the_historical_no_direct_fallback_flag(self):
        """base unit 保留旧参数是历史事实 —— 不许把它当成「已经改过了」。"""
        content = _read(EXEC_HOST / "systemd" / PROXY_UNIT)
        self.assertIn("--no-direct-fallback", content)
        self.assertIn("ts_controlplane_proxy.py", content)

    def test_tunnel_keepalive_threshold_matches_measured_path_latency(self):
        """隧道的 SSH keepalive 阈值必须与**路径实际延迟**相称(2026-12-08 17:0x 订正)。

        实测(同日 17:0x, 连续 20 次 SSH 连接):
            exec-host-01 -> tencent-sv : 20/20 成功, 单次握手 2.65 ~ **18.68 秒**
            MBP -> tencent-sv (同出口同 NAT, 对照): 19/20 成功, 2.54 ~ 13.39 秒
            exec-host-01 -> hk-vm (境外, 对照): 1 ~ 2 秒
        离散耗时 2.6 / 5.3 / 7.5 / 18.7 秒正是 **TCP 重传 RTO 指数退避**的特征
        ⇒ 是「我们这个出口 IP ↔ 腾讯云」这条路径**丢包**, 不是对端故障。

        旧阈值 `ServerAliveInterval=10` + `ServerAliveCountMax=2` = **20 秒无响应即自杀**
        ⇒ 隧道自己把「慢」判成「断」, 反复重连:
          既拖慢控制面探测, 又持续给对端(腾讯云云镜)加压、加重风控判定。
        ⇒ 阈值必须放宽到 30 × 6 = **180 秒**。
        ⚠ 放宽不拖慢真故障恢复: 隧道真断时 SSH 进程会因 TCP 层错误自行退出,
          systemd 的 Restart=always 立刻重连 —— keepalive 只用于发现「半开连接」。
        """
        for unit in TUNNEL_UNITS:
            base = _read(EXEC_HOST / "systemd" / unit)
            with self.subTest(unit=unit):
                self.assertIn(
                    "-o ServerAliveInterval=30",
                    base,
                    f"{unit} 的 keepalive 间隔必须是 30 秒",
                )
                self.assertIn(
                    "-o ServerAliveCountMax=6",
                    base,
                    f"{unit} 的 keepalive 次数必须是 6(= 180 秒总阈值)",
                )
                self.assertNotIn(
                    "-o ServerAliveInterval=10",
                    base,
                    f"{unit} 不得再用 20 秒总阈值(与实测路径延迟不匹配, 会误杀隧道)",
                )
                self.assertNotIn(
                    "-o ServerAliveCountMax=2",
                    base,
                    f"{unit} 不得再用 20 秒总阈值(与实测路径延迟不匹配, 会误杀隧道)",
                )

    def test_tunnel_keepalive_change_is_documented_in_the_unit(self):
        """keepalive 阈值为什么是 180 秒, 必须写在 unit 里(后人改回去时能看到依据)。"""
        for unit in TUNNEL_UNITS:
            base = _read(EXEC_HOST / "systemd" / unit)
            with self.subTest(unit=unit):
                self.assertIn("18.68", base, f"{unit} 必须记下实测到的最大握手耗时")
                self.assertIn("RTO", base, f"{unit} 必须记下离散耗时是 TCP 重传退避的特征")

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

    def test_proxy_dropin_50_http_upstream_plus_three_socks_racing(self):
        """当前线上最高优先级 drop-in 50-：HTTP .208:17894 + 三条健康 SOCKS 并行竞速 + 静默日志。"""
        path = DROPINS / f"{PROXY_UNIT}.d" / "50-http-upstream-fleet-svc-b.conf"
        self.assertTrue(path.is_file(), "缺线上生效 drop-in 50- 的仓内落账")
        content = _read(path)
        self.assertRegex(content, r"(?m)^ExecStart=$")
        http_upstreams = re.findall(r"--http-upstream\s+(\S+)", content)
        upstreams = re.findall(r"--upstream\s+(\S+)", content)
        self.assertEqual(http_upstreams, ["192.168.77.208:17894"])
        self.assertEqual(
            upstreams,
            ["127.0.0.1:17891", "127.0.0.1:17892", "127.0.0.1:17893"],
        )
        self.assertIn("--quiet-allow", content)
        self.assertNotIn("--no-direct-fallback", content)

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


class NodeExporterSystemdCollectorTests(unittest.TestCase):
    def test_controlplane_systemd_dropin_tracks_deployed_config(self):
        p = DROPINS / "node_exporter.service.d" / "20-systemd-controlplane-collector.conf"
        self.assertTrue(p.is_file())
        text = p.read_text(encoding="utf-8")
        self.assertRegex(text, r"(?m)^ExecStart=$")
        for flag in ("--collector.systemd ", "--collector.systemd.unit-include=", "--collector.systemd.enable-restarts-metrics", "--collector.systemd.enable-start-time-metrics"):
            self.assertIn(flag, text)
        for unit_pat in ("ts-controlplane-proxy", "ts-proxy-", "tailscaled", "node_exporter"):
            self.assertIn(unit_pat, text)
