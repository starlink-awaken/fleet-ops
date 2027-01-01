"""derp_proxy_allowlist_check.py 的口径契约。

背景 (2026-12-21, 台账 §0.88): 新增 DERP Region 906 时只改了 config/derp_map.toml,
没同步代理白名单 ⇒ 自家代理把自家 DERP 判成 403 ⇒ 全部节点 Health 长期挂告警。
本用例钉住三件事:
  1. 当前在册 region 与白名单一致(回归护栏);
  2. 删掉一个在册 region 的登记 ⇒ 检查器必须**报错**, 而不是静默通过;
  3. 白名单里留着已撤收端点 ⇒ 也必须报出来。
"""
import json
import subprocess
import sys
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CHECKER = ROOT / "tools" / "derp_proxy_allowlist_check.py"
sys.path.insert(0, str(ROOT / "tools"))

import derp_proxy_allowlist_check as mod  # noqa: E402


def _run(args: list[str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(CHECKER), *(args or [])],
        capture_output=True, text=True, check=False,
        stdin=subprocess.DEVNULL, timeout=30,
    )


class DerpProxyAllowlistTests(unittest.TestCase):
    def test_current_regions_are_all_allowlisted(self):
        """当前真源: config/derp_map.toml 的每个 region 都必须在代理白名单里。"""
        missing, extra = mod.check()
        self.assertEqual(missing, [], f"有 region 未登记进代理白名单: {missing}")
        self.assertEqual(extra, [], f"白名单里有不在册端点: {extra}")

    def test_checker_exits_zero_when_consistent(self):
        result = _run()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("一致", result.stdout)

    def test_json_output_shape(self):
        result = _run(["--json"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["missing_from_allowlist"], [])
        self.assertEqual(payload["stale_in_allowlist"], [])
        self.assertEqual(payload["projection"]["status"], "MATCH")
        self.assertIn("expected_dial_hosts", payload["projection"])
        self.assertIn("active_allowlist_hosts", payload["projection"])
        self.assertIsInstance(payload["exceptions"], list)

    def test_projection_keeps_retired_exceptions_explicit(self):
        result = mod.projection_check()
        exceptions = {item["host"]: item["reason"] for item in result["exceptions"]}
        self.assertIn("120.48.23.127", exceptions)
        self.assertIn("43.173.115.36", result["projection"]["active_allowlist_hosts"])
        self.assertNotIn("120.48.23.127", result["projection"]["active_allowlist_hosts"])

    def test_projection_reports_drift_without_losing_exception_reason(self):
        original = mod.proxy.DEFAULT_ALLOW_FLEET_DERP_HOSTS
        try:
            mod.proxy.DEFAULT_ALLOW_FLEET_DERP_HOSTS = frozenset(
                h for h in original if h != "82.156.154.76"
            ) | {"203.0.113.77"}
            result = mod.projection_check()
            self.assertEqual(result["projection"]["status"], "DRIFT")
            self.assertTrue(any("82.156.154.76" in item for item in result["missing_from_allowlist"]))
            self.assertIn("203.0.113.77", result["stale_in_allowlist"])
            self.assertIn("120.48.23.127", {item["host"] for item in result["exceptions"]})
        finally:
            mod.proxy.DEFAULT_ALLOW_FLEET_DERP_HOSTS = original

    def test_missing_region_is_detected(self):
        """把 tencent-light 从白名单移除 ⇒ 必须报缺失(复现 §0.88 的 bug)。"""
        original = mod.proxy.DEFAULT_ALLOW_FLEET_DERP_HOSTS
        try:
            mod.proxy.DEFAULT_ALLOW_FLEET_DERP_HOSTS = frozenset(
                h for h in original if h != "82.156.154.76")
            missing, _ = mod.check()
            self.assertTrue(
                any("82.156.154.76" in item for item in missing),
                f"移除 82.156.154.76 后应报缺失, 实际: {missing}",
            )
        finally:
            mod.proxy.DEFAULT_ALLOW_FLEET_DERP_HOSTS = original

    def test_stale_endpoint_is_detected(self):
        """白名单里多一个不在册的自建 IP ⇒ 必须报出来。"""
        original = mod.proxy.DEFAULT_ALLOW_FLEET_DERP_HOSTS
        try:
            mod.proxy.DEFAULT_ALLOW_FLEET_DERP_HOSTS = frozenset(
                {*original, "203.0.113.77"})
            _, extra = mod.check()
            self.assertIn("203.0.113.77", extra)
        finally:
            mod.proxy.DEFAULT_ALLOW_FLEET_DERP_HOSTS = original

    def test_known_retired_entries_are_not_flagged(self):
        """已知倒备/候选条目不算漂移(否则检查器会天天红, 失去意义)。"""
        for host, reason in mod.KNOWN_RETIRED.items():
            with self.subTest(host=host):
                self.assertTrue(reason, f"{host} 必须写明保留理由")

    def test_source_pins_tencent_light_in_allowlist(self):
        """白名单源码里必须**字面**有 82.156.154.76 —— 防「靠运行时补丁绕过」。"""
        text = (ROOT / "tools" / "ts_controlplane_proxy.py").read_text(encoding="utf-8")
        self.assertIn("82.156.154.76", text)
        self.assertIn("DEFAULT_ALLOW_FLEET_DERP_HOSTS", text)


if __name__ == "__main__":
    unittest.main()
