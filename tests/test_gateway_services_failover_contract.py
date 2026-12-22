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


if __name__ == "__main__":
    unittest.main()
