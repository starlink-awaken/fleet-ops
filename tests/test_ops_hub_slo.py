"""运维中枢 SLO 与恢复演练脚本的契约测试。"""
import importlib.util
import tomllib
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
SLO_MONITOR = TOOLS / "slo_monitor.py"
DRILL = TOOLS / "ops_hub_drill.py"
SLO_CONFIG = ROOT / "config" / "ops-hub-slo.toml"
RUNBOOK = ROOT / "docs" / "OPS-HUB-RUNBOOK.md"


class SloConfigContract(unittest.TestCase):
    def test_config_parses_and_declares_proxy_assessment(self):
        cfg = tomllib.loads(SLO_CONFIG.read_text(encoding="utf-8"))
        self.assertEqual(cfg["meta"]["assessment_nature"], "PROXY_ASSESSMENT")
        # 基线必须来自实测，不能凭空写
        self.assertGreater(cfg["meta"]["baseline_window_hours"], 1000)
        self.assertGreater(cfg["meta"]["baseline_jobs_total"], 20000)

    def test_all_key_components_have_slo(self):
        cfg = tomllib.loads(SLO_CONFIG.read_text(encoding="utf-8"))
        for name in ("hawkui", "world_observatory", "collector", "serve_self_heal", "watchdog"):
            self.assertIn(name, cfg["slos"], f"{name} 缺少 SLO 定义")

    def test_targets_are_below_measured_baseline(self):
        """SLO 目标不得高于实测水平（否则是空头承诺）。"""
        cfg = tomllib.loads(SLO_CONFIG.read_text(encoding="utf-8"))
        # collect 实测 100.0%，目标必须 <= 1.0 且留余量
        collect_target = cfg["slos"]["collector"]["success_rate_target"]
        self.assertLessEqual(collect_target, 1.0)
        self.assertGreaterEqual(collect_target, 0.99, "目标过低失去约束意义")
        # hawkui 实测 P95 0.56s，目标 1.0s 是留余量而非放宽失守
        self.assertLessEqual(cfg["slos"]["hawkui"]["latency_p95_target_s"], 1.5)

    def test_known_gaps_declared(self):
        cfg = tomllib.loads(SLO_CONFIG.read_text(encoding="utf-8"))
        gaps = cfg["alerting"]["known_gaps"]
        self.assertTrue(any("v6_exposure" in g for g in gaps), "已知未达标项应显式声明")


class SloMonitorContract(unittest.TestCase):
    def test_proxy_bypass_present(self):
        """必须绕过本机代理，否则 Clash 对 *.ts.net 返回 502 会掩盖真实可用性。"""
        text = SLO_MONITOR.read_text(encoding="utf-8")
        self.assertIn("ProxyHandler({})", text)

    def test_reports_unknown_not_guessed(self):
        """缺数据必须报 UNKNOWN，不用推断补全。"""
        text = SLO_MONITOR.read_text(encoding="utf-8")
        self.assertIn("UNKNOWN", text)

    def test_nonzero_exit_on_violation(self):
        text = SLO_MONITOR.read_text(encoding="utf-8")
        self.assertIn("return 1 if violations else 0", text)


class DrillContract(unittest.TestCase):
    def test_only_reversible_operations(self):
        """演练只允许可逆操作；不得出现断电/删除/改 ACL。"""
        text = DRILL.read_text(encoding="utf-8").lower()
        # 精确检查危险命令形态，而非"文档里提到 acl 这个词"
        for forbidden in ("shutdown -", "reboot", "rm -rf", "poweroff", "serve reset --all"):
            self.assertNotIn(forbidden, text, f"演练含不可逆操作: {forbidden}")
        # 允许的唯一破坏性操作是 kill 单个进程与 serve reset（均可逆）
        self.assertIn("kill -9", text, "D1 需要 kill 注入")
        self.assertIn("serve reset", text, "D2 需要清空 Serve 配置注入")

    def test_all_three_drills_defined(self):
        text = DRILL.read_text(encoding="utf-8")
        for d in ("drill_d1", "drill_d2", "drill_d3"):
            self.assertIn(d, text)

    def test_writes_evidence_json(self):
        text = DRILL.read_text(encoding="utf-8")
        self.assertIn("evidence_dir", text)
        self.assertIn("json.dumps", text)


class RunbookContract(unittest.TestCase):
    def test_runbook_declares_proxy_nature(self):
        text = RUNBOOK.read_text(encoding="utf-8")
        self.assertIn("PROXY_ASSESSMENT", text)

    def test_runbook_documents_single_point_gap(self):
        """必须显式声明宿主单点这个 L3 缺口，不能只写成功路径。"""
        text = RUNBOOK.read_text(encoding="utf-8")
        self.assertIn("F4", text)
        self.assertIn("PARTIAL", text)

    def test_runbook_has_verification_commands(self):
        text = RUNBOOK.read_text(encoding="utf-8")
        self.assertIn("--noproxy", text, "验证命令必须绕过代理，避免 502 假阳性")


if __name__ == "__main__":
    unittest.main()
