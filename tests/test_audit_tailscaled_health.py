import contextlib
import io
import re
import shutil
import subprocess
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
AUDIT = REPO / "tools" / "audit-tailscaled-health.sh"
FIX04 = REPO / "tools" / "fix-unit-mac-04-controlplane.sh"


def _extract_dns_snippet(body: str) -> str:
    """取出审计脚本里 DNS 判定那段内嵌 python（**跑的就是仓内那份**）。"""
    idx = body.index("DNS->controlplane")
    start = body.index("python3 -c '", idx) + len("python3 -c '")
    end = body.index("' 2>/dev/null", start)
    return body[start:end]


def _run_dns_snippet(snippet: str, v4_addrs, v6_addrs=()) -> str:
    """用假 socket 跑那段 python（不联网、不读机器状态）。"""
    fake = types.ModuleType("socket")
    fake.AF_INET = 2
    fake.AF_INET6 = 10

    def _getaddrinfo(host, port, *args, **kwargs):
        out = [(2, 1, 6, "", (a, port)) for a in v4_addrs]
        out += [(10, 1, 6, "", (a, port, 0, 0)) for a in v6_addrs]
        return out

    fake.getaddrinfo = _getaddrinfo
    buf = io.StringIO()
    with mock.patch.dict(sys.modules, {"socket": fake}):
        with contextlib.redirect_stdout(buf):
            exec(snippet, {})  # noqa: S102 —— 跑的就是仓内脚本里的那段判定
    return buf.getvalue().strip()


class ControlplaneJudgementTests(unittest.TestCase):
    """tailscaled 控制面体检脚本的判据必须对（2026-12-11 订正）。

    背景：旧版审计脚本把 DNS 解析到的 192.200.0.x 判成「假地址/错误段」⇒ **假阳性**。
    Tailscale 控制面**就在** 192.200.0.0/16（仓内台账 §0.17/§0.19 实证：
    controlplane 实连 peer = 192.200.0.104；getent/dig @8.8.8.8 给 192.200.0.107/113/114，
    当时被判「正确 A 记录 ⇒ DNS 未被污染」）。

    真隐患是 **IPv6 拨不通**：unit-mac-04 的 tailscaled 日志是
    `dial tcp [2606:b740:49::107]:443: connect: operation timed out`
    ⇒ DNS 正常、A 记录正常，是 IPv6 路径不可达 ⇒ tailscaled 优先拨 v6 ⇒ 被登出。

    ⇒ 下面第一条是**行为**断言（跑仓内那段判定），其余是口径/只读断言。
    """

    @classmethod
    def setUpClass(cls):
        cls.body = AUDIT.read_text()
        cls.snippet = _extract_dns_snippet(cls.body)

    def test_audit_script_exists_and_is_valid_bash(self):
        """仓内惯例：tools/ 下用显式解释器调用的脚本（bash tools/xxx.sh）统一 644，
        带可执行位的是被 cron/launchd 当命令跑的那批（cycle.sh / sync-*.sh / watchdog*.sh）
        ⇒⇒ 这里只锁「存在 + 语法正确」，不拿可执行位当契约。"""
        self.assertTrue(AUDIT.is_file(), f"{AUDIT} 不在仓库里")
        if shutil.which("bash") is None:
            self.skipTest("本机没有 bash")
        proc = subprocess.run(["bash", "-n", str(AUDIT)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, f"语法错: {proc.stderr}")

    def test_controlplane_range_is_not_flagged_as_abnormal(self):
        """控制面权威段内的地址 ⇒ 必须判 OK（这条锁的是行为，不是字符串）。"""
        out = _run_dns_snippet(self.snippet, ["192.200.0.103", "192.200.0.105"])
        self.assertTrue(out.startswith("OK"), f"控制面地址被误判为异常: {out}")
        self.assertIn("192.200.0.103", out)

    def test_address_outside_controlplane_range_is_flagged(self):
        """段外地址才值得看一眼 ⇒ 判据不许被改成「一律 OK」。"""
        out = _run_dns_snippet(self.snippet, ["10.11.12.13"])
        self.assertTrue(out.startswith("⚠"), f"段外地址没被标出来: {out}")
        self.assertIn("10.11.12.13", out)

    def test_dns_snippet_reports_v4_and_v6(self):
        out = _run_dns_snippet(self.snippet, ["192.200.0.103"], ["2606:b740:49::101"])
        self.assertIn("v4=", out)
        self.assertIn("v6=", out)
        self.assertIn("2606:b740:49::101", out)

    def test_audit_script_must_not_ship_fake_label(self):
        self.assertNotIn("fake", self.body,
                         "控制面地址不是假地址，不许再贴这个标签")
        self.assertIn("192.200.0.0/16", self.body,
                      "必须写明控制面权威段，让读脚本的人知道依据")

    def test_audit_script_measures_v4_and_v6_separately(self):
        self.assertIn("curl -4", self.body, "必须单独实测 v4 控制面")
        self.assertIn("curl -6", self.body,
                      "必须单独实测 v6 控制面（unit-mac-04 同类隐患的真判据）")

    def test_audit_script_stays_read_only(self):
        """体检脚本只读：命令位置不许出现写动作（行首命令匹配，避开 tcp/grep 之类误伤）。"""
        forbidden = [
            r"(?m)^\s*rm\s", r"(?m)^\s*mv\s", r"(?m)^\s*cp\s", r"(?m)^\s*tee\s",
            r"(?m)^\s*systemctl\s", r"launchctl\s+(bootstrap|bootout|kickstart|load|unload)\b",
            r"defaults\s+write", r"(?m)^\s*>",
        ]
        for pattern in forbidden:
            with self.subTest(pattern=pattern):
                self.assertIsNone(re.search(pattern, self.body),
                                  f"体检脚本必须只读，命中 {pattern}")

    def test_fix_script_no_longer_blames_dns(self):
        body = FIX04.read_text()
        self.assertNotIn("192.200.0.x（错误地址）", body,
                         "DNS 解析到 192.200.0.x 是正确的，不许说成错误地址")
        self.assertIn("192.200.0.0/16", body, "必须写明控制面权威段")
        self.assertIn("IPv6", body, "真因是 IPv6 路径不可达，必须写明")


class FleetFallbackTests(unittest.TestCase):
    """T0 横向审计必须把可验证的旁路纳入探测路径。"""

    @classmethod
    def setUpClass(cls):
        cls.body = AUDIT.read_text()

    def test_mac04_uses_lan_fallback_through_hv01(self):
        self.assertIn('unit-mac-04)', self.body)
        self.assertIn('xiamingxing@192.168.77.204', self.body)
        self.assertIn('direct LAN', self.body)
        self.assertIn('collector-guard', self.body)
        self.assertIn("'sh -s --'", self.body)
        self.assertIn("exec /bin/bash -s -- --local", self.body)

    def test_exec_host_keeps_lan_fallback(self):
        self.assertIn('unit-hv-02)', self.body)
        self.assertIn('root@192.168.77.10', self.body)

    def test_mac04_transport_failure_is_unknown(self):
        self.assertIn('UNKNOWN (Tailscale SSH 与 LAN fallback 均不可用，未判定服务健康)', self.body)
        self.assertIn("grep -Eqi 'permission denied|authentication|timed out|banner exchange|unknown port|no route'", self.body)

    def test_nas_unknown_is_explicitly_scoped(self):
        self.assertIn('UNKNOWN (Tailscale 在容器内，当前 SSH 账号无 Docker socket 权限)', self.body)
        self.assertIn('[ "$node_rc" -eq 2 ]', self.body)
        self.assertIn('[ "$node" = "unit-nas-01" ]', self.body)


if __name__ == "__main__":
    unittest.main()
