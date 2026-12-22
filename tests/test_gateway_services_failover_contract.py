"""生产 /services 主备切换验证工具（tools/gateway_services_failover.py）的契约。

## 为什么要有这条契约
2026-12-22：受保护路径（/services）的主备切换当时**取不到证** —— 网关口令只有
APR1 哈希，体系内没有明文来源 ⇒ 那一条只能登记为 UNKNOWN。
本工具是为「凭据到位后」准备的验证器。它最危险的地方有三处，必须钉住：

  1. **没凭据时不能假装跑过**（否则会出现「已验证」的假绿记录）；
  2. **凭据不能进 argv / 不落盘**（否则等于把口令复制到另一台机的进程列表里）；
  3. **停主之后必须拉回来**（验证脚本把中枢搞挂 ⇒ 那是事故不是测试）。

本测试把这三条变成可执行的断言。
"""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tools"))

from tools import gateway_failover as gf  # noqa: E402
from tools import gateway_services_failover as gsf  # noqa: E402

TOOL = REPO / "tools" / "gateway_services_failover.py"


class FailoverToolContract(unittest.TestCase):
    # ── 1) 没凭据就拒绝运行（不能假绿）─────────────────────────
    def test_without_credential_it_refuses_to_run(self):
        env = dict(os.environ)
        env.pop("GATEWAY_AUTH", None)
        env["HOME"] = tempfile.mkdtemp(prefix="fo-empty-home-")
        p = subprocess.run([sys.executable, str(TOOL)], env=env,
                           capture_output=True, text=True, timeout=60,
                           stdin=subprocess.DEVNULL)
        self.assertEqual(p.returncode, 2, "缺凭据时应以退出码 2 拒绝运行")
        self.assertIn("未执行", p.stdout)
        self.assertNotIn("基线", p.stdout, "缺凭据时连基线都不该开始")

    # ── 2) 凭据不进 argv / 不落盘 ─────────────────────────────
    def test_credential_travels_via_stdin_not_argv(self):
        src = TOOL.read_text(encoding="utf-8")
        self.assertIn('"-K", "-"', src, "凭据要走 curl 的 stdin 配置")
        self.assertNotIn("-u ", src, "不许用 curl -u（凭据会进 argv）")

    # ── 3) 停主之后一定拉回 ───────────────────────────────────
    def test_primary_is_restored_in_finally(self):
        src = TOOL.read_text(encoding="utf-8")
        self.assertIn("finally:", src, "停主必须在 finally 里复位")
        self.assertIn("start_primary(", src)
        self.assertIn("stop_primary(", src)

    # ── 4) 负控默认关（它会同时停主与备用）────────────────────
    def test_negative_control_is_opt_in(self):
        src = TOOL.read_text(encoding="utf-8")
        self.assertIn('action="store_true"', src)
        self.assertNotIn("default=True", src, "负控必须默认关")

    # ── 5) 目标与 BACKENDS / 单元名一致（别打错机器）──────────
    def test_targets_match_backend_topology(self):
        self.assertEqual(gsf.HUB_IP, gf.HUB, "主后端 IP 必须与 BACKENDS 一致")
        self.assertIn(("primary", gf.HUB, 18636), gf.BACKENDS["services_api_be"])
        self.assertEqual(gsf.PRIMARY_UNIT, "fleet-services-api.service")

    # ── 6) 基线不通就不许推进破坏性步骤 ───────────────────────
    def test_baseline_failure_does_not_stop_anything(self):
        """用错口令（基线必然不通）⇒ 必须**不**碰主/备用。"""
        env = dict(os.environ)
        env["GATEWAY_AUTH"] = "genesis:definitely-wrong-password"
        p = subprocess.run([sys.executable, str(TOOL), "--failback-wait", "0"], env=env,
                           capture_output=True, text=True, timeout=120,
                           stdin=subprocess.DEVNULL)
        self.assertEqual(p.returncode, 1, "基线不通应退出码 1")
        self.assertIn("基线", p.stdout)
        self.assertNotIn("停主", p.stdout,
                         "基线不通时不得停主（否则把验证变成事故）")


class FailoverToolVantage(unittest.TestCase):
    """跳板（--ssh-jump）与取证视角（--gw-curl-via）的行为契约。

    ## 为什么要有这组契约
    2026-12-22 实测：站点 tailnet 到家侧的链路会**分钟级剧烈抖动**——
    家侧→网关 22/8443 全 CLOSED、`tailscale ping` 无回包，
    而**中枢→网关 8443 恒 200**。
    这时「打不通」是**路断了**，不是「网关挂了」；两者必须能分开，
    否则验证工具会把链路抖动误判成生产故障（或反过来把故障当抖动放过）。

    ⇒ 三条硬要求：
      1. 跳板只在**目标不是跳板自身**时才套（别自己跳自己）；
      2. 换视角时**凭据仍然只走 stdin**（不进 argv、不落盘）；
      3. 视角与跳板必须**出现在输出里**，读日志的人才知道证据从哪打的。
    """

    @staticmethod
    def _fake_run(calls, stdout='{"services": []}__CODE__200', rc=0):
        def fake(cmd, stdin_data="", timeout=30):
            calls.append({"cmd": list(cmd), "stdin": stdin_data})
            return rc, stdout, ""
        return fake

    # ── 1) 跳板确实生效 ─────────────────────────────────────
    def test_jump_adds_proxy_jump_to_ssh_argv(self):
        calls = []
        with mock.patch.object(gsf, "_run", side_effect=self._fake_run(calls)):
            gsf.ssh_cmd("ops@unit-net-01", "echo hi", jump="ops@unit-ops-01")
        self.assertIn("-J", calls[0]["cmd"], "跳板必须落到 ssh 的 -J 参数")
        self.assertIn("ops@unit-ops-01", calls[0]["cmd"])

    # ── 2) 目标==跳板时不套跳板（别自己跳自己）──────────────
    def test_jump_is_skipped_when_target_is_the_jump_itself(self):
        calls = []
        with mock.patch.object(gsf, "_run", side_effect=self._fake_run(calls)):
            gsf.ssh_cmd("ops@unit-ops-01", "echo hi", jump="ops@unit-ops-01")
        self.assertNotIn("-J", calls[0]["cmd"])

    # ── 3) 默认仍走本机 curl（不改变既有行为）──────────────
    def test_default_vantage_is_local_curl(self):
        calls = []
        with mock.patch.object(gsf, "_run", side_effect=self._fake_run(calls)):
            gsf.fetch_services("https://gw:8443", "genesis:TOPSECRET")
        self.assertEqual(calls[0]["cmd"][0], "curl")
        self.assertIn("-K", calls[0]["cmd"], "凭据仍走 curl 的 stdin 配置")

    # ── 4) 换视角后凭据依然只在 stdin 里 ───────────────────
    def test_via_uses_ssh_and_keeps_credential_out_of_argv(self):
        calls = []
        with mock.patch.object(gsf, "_run", side_effect=self._fake_run(calls)):
            code, body, err = gsf.fetch_services("https://gw:8443", "genesis:TOPSECRET",
                                                 via="ops@vantage")
        self.assertEqual(code, 200, "受保护路径应解析出 http_code")
        self.assertEqual(body, '{"services": []}')
        self.assertEqual(calls[0]["cmd"][0], "ssh", "换视角后请求由该 vantage 代发")
        self.assertIn("ops@vantage", calls[0]["cmd"])
        self.assertNotIn("TOPSECRET", " ".join(calls[0]["cmd"]),
                         "凭据绝不能进 argv（会出现在远端 ps 里）")
        self.assertIn("TOPSECRET", calls[0]["stdin"], "凭据只走 stdin")

    # ── 5) 视角/跳板必须出现在输出里（读日志的人才知道证据从哪打）──
    def test_vantage_and_jump_are_reported_in_output(self):
        src = TOOL.read_text(encoding="utf-8")
        self.assertIn("取证视角", src, "输出头部要写明取证视角")
        self.assertIn("via_note", src, "每条检查的证据里要带 vantage")
        self.assertIn("--ssh-jump", src)
        self.assertIn("--gw-curl-via", src)

    # ── 6) 命令行开关真的存在（--help 里可见）──────────────
    def test_cli_exposes_jump_and_via_options(self):
        p = subprocess.run([sys.executable, str(TOOL), "--help"], capture_output=True,
                           text=True, timeout=60, stdin=subprocess.DEVNULL)
        self.assertEqual(p.returncode, 0)
        self.assertIn("--ssh-jump", p.stdout)
        self.assertIn("--gw-curl-via", p.stdout)


if __name__ == "__main__":
    unittest.main()
