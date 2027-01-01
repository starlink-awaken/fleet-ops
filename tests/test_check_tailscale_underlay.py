"""tools/check-tailscale-underlay.sh 的契约测试。

背景 (2026-12-21 实测, 见 docs/INCIDENT-2026-12-18-unit-site-network-outage.md §5.9 十五):
    17893 的底座已从 WireGuard 迁到 Tailscale/DERP, 但那条链路的**可观测性**只有一次性手测:
    没有一个工具能在「底座又断了」时立刻把状态读出来。于是补了这个只读复检工具。

    这份测试锁住四件容易被后人「顺手改坏」的事:
      1) 工具必须**只读** —— 不许出现任何改状态的动作(重启/改 ACL/写远端文件);
      2) 判据不许退回「unit 报 active 就算数」—— 那正是旧底座的假绿坑;
      3) 探测必须带**控制探针** —— 否则「探不通」分不清是底座坏还是探针坏;
      4) ACL 核对必须是**只读 GET**, 不许在本工具里改 ACL;
    另外锁住拓扑默认值, 免得后人把 IP 写错还不自知。

    工具本身在本仓是**新文件**(只读诊断) ⇒ 这里补一条「它必须 shellcheck 干净」
    的契约, 免得它带着告警进仓; 同时契约它**已被 CI 的 shellcheck 步骤纳入**
    (见 .github/workflows/ci.yml), 免得后人把它从名单里悄悄删掉。
"""
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
TOOL = REPO / "tools" / "check-tailscale-underlay.sh"
INCIDENT = REPO / "docs" / "INCIDENT-2026-12-18-unit-site-network-outage.md"
CI_WORKFLOW = REPO / ".github" / "workflows" / "ci.yml"
UNIT = REPO / "hosts" / "exec-host-01" / "systemd" / "ts-proxy-tunnel-wg-hk.service"


def _body() -> str:
    return TOOL.read_text(encoding="utf-8")


class ToolPresenceTests(unittest.TestCase):
    def test_tool_exists_and_is_bash(self):
        self.assertTrue(TOOL.is_file(), "tools/check-tailscale-underlay.sh 必须存在")
        body = _body()
        self.assertTrue(body.startswith("#!/usr/bin/env bash"), "必须有 bash shebang")
        self.assertIn("只读", body, "必须在注释里声明只读性质")

    def test_defaults_match_real_topology(self):
        """默认值必须是本次迁移实测过的真实拓扑, 不是占位符。"""
        body = _body()
        for needle in (
            "FLEETOPS_TS_SITE_HOST:-exec-host-01",
            "FLEETOPS_TS_CLOUD_HOST:-hk-vm",
            "FLEETOPS_TS_CLOUD_IP:-100.102.71.17",
            "FLEETOPS_TS_SITE_IP:-100.100.39.106",
            "FLEETOPS_TS_SOCKS_PORT:-17893",
            "FLEETOPS_TS_TUNNEL_UNIT:-ts-proxy-tunnel-wg-hk.service",
        ):
            self.assertIn(needle, body, f"默认值必须含 {needle}")

    def test_exit_codes_documented(self):
        body = _body()
        for code in (
            "0 = OK",
            "2 = DEGRADED",
            "3 = FAILED",
            "4 = UNDETERMINED",
            "5 = PRECONDITION",
        ):
            self.assertIn(code, body, f"退出码 {code} 必须在脚本里写清楚")

    def test_tool_is_documented_in_incident(self):
        inc = INCIDENT.read_text(encoding="utf-8")
        self.assertIn("check-tailscale-underlay.sh", inc, "新工具必须在事件台账里有落档")

    def test_tool_is_in_ci_shellcheck_list(self):
        """工具是值班第一眼要看的诊断器 ⇒ 必须被 CI 的 shellcheck 步骤覆盖。"""
        ci = CI_WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("tools/check-tailscale-underlay.sh", ci, "CI shellcheck 名单里必须有它")


class ToolReadOnlyTests(unittest.TestCase):
    """这个工具只能取证, 不能有任何会改状态的动作。"""

    FORBIDDEN = (
        "wg set",
        "wg-quick down",
        "wg-quick up",
        "iptables -A",
        "iptables -I",
        "iptables -D",
        "nft add",
        "nft delete",
        "systemctl restart",
        "systemctl stop",
        "systemctl start",
        "systemctl enable",
        "systemctl disable",
        "tailscale set",
        "tailscale up",
        "kill ",
        "reboot",
        "shutdown",
        "rm -rf",
    )

    def test_no_mutating_commands(self):
        body = _body()
        for token in self.FORBIDDEN:
            self.assertNotIn(token, body, f"只读工具里不允许出现 {token!r}")

    def test_no_acl_write_in_tool(self):
        """ACL 核对必须只读 —— 不许在这个诊断工具里改 ACL。"""
        body = _body()
        self.assertIn("/api/v2/tailnet/-/acl", body)
        self.assertNotIn("-X POST", body, "诊断工具不许写 ACL")
        self.assertNotIn("-X PUT", body, "诊断工具不许写 ACL")
        self.assertNotIn("If-Match", body, "诊断工具不需要 ETag 并发保护(那是写入才用的)")

    def test_api_token_is_never_printed(self):
        """token 只许进请求头, 不许回显。"""
        body = _body()
        self.assertIn("Authorization: Bearer $KEY", body)
        # 逐行找「既提到 $KEY 又在打印」的组合（单纯出现 $KEY 是允许的）
        offenders = [
            line
            for line in body.splitlines()
            if "$KEY" in line
            and re.search(r"\b(echo|printf)\b", line)
            and "Authorization" not in line
        ]
        self.assertEqual(offenders, [], f"不许回显 token: {offenders}")

    def test_no_local_temp_files_are_created(self):
        """本地不落临时文件 ⇒ 不需要清理逻辑(也就不需要 rm)。"""
        body = _body()
        self.assertNotIn("mktemp", body, "本工具不该落本地临时文件")
        self.assertNotIn("trap ", body, "本工具不该有需要清理的本地状态")

    def test_remote_commands_are_read_only_queries(self):
        """远端只跑只读查询: ss / systemctl show|is-active / tailscale status|ping|ip / nc / curl。"""
        body = _body()
        for needle in (
            "ss -ltn",
            "systemctl is-active",
            "systemctl show",
            "tailscale status --json",
            "tailscale ping",
            "tailscale ip -4",
        ):
            self.assertIn(needle, body, f"远端读数应包含 {needle}")
        # 远端不得有写重定向（2>/dev/null 是丢弃, 不是写文件）
        self.assertNotRegex(body, r">>?\s*/(tmp|etc|var|root)/", "远端命令不得写文件")
        self.assertNotIn("tee ", body, "远端命令不得写文件")
        self.assertNotIn("scp ", body, "不得往远端拷文件")


class VerdictLogicTests(unittest.TestCase):
    """判据不许退回「unit 报 active 就算数」—— 那正是旧底座的假绿坑。"""

    def test_listen_port_is_the_primary_signal(self):
        body = _body()
        self.assertIn("SOCKS_LISTENING", body)
        self.assertIn("17893 未监听", body)
        self.assertIn("假绿", body, "必须写明 unit 报 active 不作数")

    def test_unit_underlay_must_be_tailnet_not_wireguard(self):
        """底座一旦退回 WireGuard(实测不通)必须判 FAILED。"""
        body = _body()
        self.assertIn("UNIT_UNDERLAY", body)
        self.assertIn("wireguard(10.200.77.x)", body)
        self.assertIn("退回 WireGuard", body)

    def test_peer_visibility_follows_acl(self):
        """节点可见性严格跟随 ACL ⇒ 看不见就是降级信号。"""
        body = _body()
        self.assertIn("PEER_VISIBLE", body)
        self.assertIn("可见性跟随 ACL", body)

    def test_control_probe_exists(self):
        """探测必须带控制探针, 否则「探不通」分不清是底座坏还是探针坏。"""
        body = _body()
        self.assertIn("CONTROL_TCP22_SELF", body)
        self.assertIn("控制探针", body)

    def test_cloud_side_cross_check_exists(self):
        """端口在听 ≠ 隧道真建链 ⇒ 必须从云端侧交叉核对 established 会话。"""
        body = _body()
        self.assertIn("CLOUD_TUNNEL_SESSIONS", body)

    def test_e2e_through_socks_is_checked(self):
        body = _body()
        self.assertIn("socks5h://127.0.0.1:", body)
        self.assertIn("E2E_HTTP", body)

    def test_transport_classified_direct_vs_derp(self):
        body = _body()
        self.assertIn("TRANSPORT", body)
        self.assertIn("via DERP", body)
        self.assertIn("非直连", body)


class TailscaleJsonShapeTests(unittest.TestCase):
    """tailscale status --json 的字段名随版本变过 ⇒ 判据要同时认新旧两种。"""

    def test_peer_lookup_accepts_both_address_field_names(self):
        body = _body()
        self.assertIn('p.get("TailscaleIPs")', body, "必须认新版的 TailscaleIPs")
        self.assertIn('p.get("Addresses")', body, "必须认旧版的 Addresses")
        self.assertIn("AllowedIPs", body, "必须兜底看 AllowedIPs")

    def test_peer_lookup_tolerates_cidr_suffix(self):
        body = _body()
        self.assertIn('split("/")[0]', body, "AllowedIPs 里是带 /32 的 CIDR, 必须剥后缀")


class ShellcheckCleanTests(unittest.TestCase):
    """工具不在 CI 的 shellcheck 名单里 ⇒ 这里补一条, 免得它带着告警进仓。"""

    def test_tool_passes_shellcheck_when_available(self):
        if shutil.which("shellcheck") is None:
            self.skipTest("本机没有 shellcheck")
        # 只在 >= 0.9 上强制：不同版本检查项数量不同（CI 的 ubuntu runner 带 0.9/0.10，
        # 本机是 0.12）⇒ 避免把「版本差异」误报成「工具引入的告警」。
        # ⚠ 本工具已实测在 0.9.0 与 0.12.0 上都是 0 告警 ⇒ 下限取 0.9 是有依据的。
        proc_ver = subprocess.run(
            ["shellcheck", "--version"],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
            stdin=subprocess.DEVNULL,
        )
        m = re.search(r"version:\s*(\d+)\.(\d+)", proc_ver.stdout)
        if m and (int(m.group(1)), int(m.group(2))) < (0, 9):
            self.skipTest(f"shellcheck 版本过旧: {m.group(0)}")
        proc = subprocess.run(
            ["shellcheck", str(TOOL)],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
            stdin=subprocess.DEVNULL,
        )
        self.assertEqual(
            proc.returncode, 0, f"shellcheck 必须零告警:\n{proc.stdout}{proc.stderr}"
        )

    def test_tool_passes_bash_syntax_check(self):
        proc = subprocess.run(
            ["bash", "-n", str(TOOL)],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
            stdin=subprocess.DEVNULL,
        )
        self.assertEqual(proc.returncode, 0, f"bash -n 失败: {proc.stderr}")


class UnitConsistencyTests(unittest.TestCase):
    """工具的默认 unit 名 / 端口必须与仓内真源一致, 不许两边各写一份。"""

    def test_unit_name_matches_repo_unit(self):
        self.assertTrue(UNIT.is_file(), f"缺 unit: {UNIT}")
        self.assertIn(UNIT.name, _body(), "工具默认 unit 名必须与仓内 unit 文件名一致")

    def test_socks_port_matches_unit_execstart(self):
        content = UNIT.read_text(encoding="utf-8")
        m = re.search(r"(?m)^ExecStart=(.*)$", content)
        self.assertTrue(m, "unit 里必须有 ExecStart")
        self.assertIn("17893", m.group(1), "unit 的 SOCKS 端口仍是 17893")


if __name__ == "__main__":
    unittest.main()
