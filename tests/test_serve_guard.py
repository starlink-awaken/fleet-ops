"""运维中枢 Serve 自愈脚本的契约测试。

⚠ 2026-12-11: 实现侧把「硬编码期望」换成「从服务注册表派生期望」(提交 1b0eed7
  「V6.3 socket/期望自适应」)⇒ ⇒ 本文件的断言跟着**契约**走, 不是跟着旧函数名走:

  · 旧: EXPECTED 常量 + missing_ports(actual)   ← 期望写死在代码里, 只适用 unit-mac-03
  · 新: expected_from_registry(my_ip) + detect_drift(actual, expected)
        ← 期望从 config/tailscale-service-registry.toml 派生(L3 注册表 = 唯一策略源),
          按本机 tailnet IP 匹配 address, 只取 expose="serve" 的项

⇒ ⇒ 断言强度**不降反升**: 新契约多出来的语义(只取 serve / 按 address 过滤 /
  无期望即 PASS / 下发失败不抛异常)本文件全部覆盖。
⇒ ⇒ 旧版的两条「硬编码期望」断言改成「派生结果必须覆盖中枢的 serve 服务」——
  意图不变(自愈要覆盖中枢双服务), 但不再要求期望写死在代码里。
"""
import importlib.util
import json
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tools" / "serve_guard.py"

spec = importlib.util.spec_from_file_location("serve_guard", SCRIPT)
serve_guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(serve_guard)

# 仓内真实注册表(L3 唯一策略源)—— 用来断言「中枢的 serve 服务确实在期望里」。
REAL_REGISTRY = ROOT / "config" / "tailscale-service-registry.toml"


class ServeGuardContract(unittest.TestCase):
    def _write_registry(self, td: str, body: str) -> Path:
        path = Path(td) / "registry.toml"
        path.write_text(body, encoding="utf-8")
        return path

    def test_registry_derivation_keeps_serve_only_and_matches_address(self):
        """期望派生: 只取 expose="serve"; 给了本机 IP 就只取 address 匹配的项。"""
        body = """
[[service]]
name = "hawkui"
expose = "serve"
address = "100.93.88.38"
local_port = 3000

[[service]]
name = "observatory"
expose = "serve"
address = "100.93.88.38"
local_port = 18633

[[service]]
name = "native-one"
expose = "native"
address = "100.93.88.38"
local_port = 9999

[[service]]
name = "other-host"
expose = "serve"
address = "100.111.221.105"
local_port = 8000
"""
        with tempfile.TemporaryDirectory() as td:
            path = self._write_registry(td, body)
            with mock.patch.object(serve_guard, "SERVICE_REGISTRY", path):
                mine = serve_guard.expected_from_registry("100.93.88.38")
                other = serve_guard.expected_from_registry("100.111.221.105")
                none = serve_guard.expected_from_registry(None)
        self.assertEqual(mine, {3000: "http://127.0.0.1:3000", 18633: "http://127.0.0.1:18633"},
                         "本机的 serve 服务必须在期望里, native 的不许混进来")
        self.assertEqual(other, {8000: "http://127.0.0.1:8000"},
                         "换一台机就该只拿那台的 serve 期望")
        self.assertEqual(none, {3000: "http://127.0.0.1:3000", 18633: "http://127.0.0.1:18633",
                                8000: "http://127.0.0.1:8000"},
                         "不知道本机是谁时不过滤 address ⇒ 所有 serve 条目都要进期望")
        for port, target in mine.items():
            self.assertTrue(target.startswith("http://127.0.0.1:"), f":{port} 目标必须绑回环")
            self.assertTrue(target.endswith(f":{port}"), f":{port} 目标端口与监听端口不一致")

    def test_registry_derivation_skips_expected_stopped(self):
        """expected=stopped 表示登记但不应发布（接管演练预案）—— 不得进入 serve 期望。"""
        body = """
[[service]]
name = "live"
expose = "serve"
address = "100.93.88.38"
local_port = 3000

[[service]]
name = "standby-drill"
expose = "serve"
expected = "stopped"
address = "100.93.88.38"
local_port = 3001
"""
        with tempfile.TemporaryDirectory() as td:
            path = self._write_registry(td, body)
            with mock.patch.object(serve_guard, "SERVICE_REGISTRY", path):
                mine = serve_guard.expected_from_registry("100.93.88.38")
        self.assertEqual(mine, {3000: "http://127.0.0.1:3000"},
                         "expected=stopped 的条目不得被 serve_guard 当作需发布目标")

    def test_registry_derivation_is_fail_safe(self):
        """注册表读不到 ⇒ 期望为空 ⇒ 「无期望即 PASS」⇒ 不许抛异常、不许编造期望。"""
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "nope.toml"
            with mock.patch.object(serve_guard, "SERVICE_REGISTRY", missing):
                self.assertEqual(serve_guard.expected_from_registry("100.93.88.38"), {})
            broken = self._write_registry(td, "这不是 TOML {{{")
            with mock.patch.object(serve_guard, "SERVICE_REGISTRY", broken):
                self.assertEqual(serve_guard.expected_from_registry("100.93.88.38"), {})

    def test_real_registry_covers_the_hub_serve_services(self):
        """中枢双服务(HawkUI / 世界观察台)必须在仓内注册表里且是 expose="serve"。"""
        import tomllib

        with REAL_REGISTRY.open("rb") as fh:
            cfg = tomllib.load(fh)
        ports = {int(s["local_port"]) for s in cfg.get("service", [])
                 if s.get("expose") == "serve" and s.get("local_port")}
        self.assertIn(3000, ports, "HawkUI-Fleet 端口未纳入自愈清单")
        self.assertIn(18633, ports, "世界观察台端口未纳入自愈清单")

    def test_current_targets_parses_proxy_handlers(self):
        """serve status 的 Web/Handlers/Proxy 结构必须被正确摊平成 {端口: 代理目标}。"""
        data = {
            "Web": {
                "unit-mac-03.starling-lungfish.ts.net:3000": {
                    "Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}
                },
                "unit-mac-03.starling-lungfish.ts.net:18633": {
                    "Handlers": {"/": {"Proxy": "http://127.0.0.1:18633"}}
                },
            }
        }
        with mock.patch.object(serve_guard, "_ts", return_value=(0, json.dumps(data), "")):
            got = serve_guard.current_targets("/nonexistent.sock")
        self.assertEqual(got.get(3000), "http://127.0.0.1:3000")
        self.assertEqual(got.get(18633), "http://127.0.0.1:18633")

    def test_current_targets_ignores_malformed_keys(self):
        data = {"Web": {"no-port-key": {"Handlers": {"/": {"Proxy": "http://x"}}},
                         "h:abc": {},
                         "h:1234": {"Handlers": {"/": {}}}}}
        with mock.patch.object(serve_guard, "_ts", return_value=(0, json.dumps(data), "")):
            got = serve_guard.current_targets("/nonexistent.sock")
        self.assertEqual(got, {}, "畸形 key 与没有 Proxy 的项都不许进期望")

    def test_detect_drift_detects_absent_and_drifted(self):
        """缺失端点与代理目标漂移都必须被检出; 正常端点不许误报。"""
        expected = {3000: "http://127.0.0.1:3000", 18633: "http://127.0.0.1:18633"}
        actual = {3000: "http://127.0.0.1:3000"}
        gaps = serve_guard.detect_drift(actual, expected)
        self.assertIn(18633, gaps, "缺失端点未被检出")
        self.assertNotIn(3000, gaps, "正常端点被误报")

        drifted = {3000: "http://127.0.0.1:9999", 18633: "http://127.0.0.1:18633"}
        self.assertIn(3000, serve_guard.detect_drift(drifted, expected), "代理目标漂移未被检出")

    def test_detect_drift_with_no_expectation_is_clean(self):
        """本机没有 serve 期望 ⇒ 漂移集为空 ⇒ 「无期望即 PASS」(MBP 正是这种情况)。"""
        self.assertEqual(serve_guard.detect_drift({3000: "http://127.0.0.1:3000"}, {}), [])

    def test_apply_serve_reports_failure_without_raising(self):
        """下发失败必须返回 False 而非抛出, 否则调度周期会被打断。"""
        with mock.patch.object(serve_guard, "_ts", return_value=(1, "", "boom")):
            rc = serve_guard.apply_serve("/nonexistent.sock", 9999, "http://127.0.0.1:9999")
        self.assertFalse(rc, "下发失败必须返回 False")
        with mock.patch.object(serve_guard, "_ts", return_value=(0, "", "")):
            rc = serve_guard.apply_serve("/nonexistent.sock", 3000, "http://127.0.0.1:3000")
        self.assertTrue(rc, "下发成功必须返回 True")


if __name__ == "__main__":
    unittest.main()


class HealNoticeResolveTest(unittest.TestCase):
    """自愈 info 通知必须 send 后立刻 resolve。

    2026-12-31 实测：healed 通知从未 resolve ⇒ 永久 firing，24h 后落进
    services_api 的 stale 桶（并带「上报源可能已断」的误导提示）。
    """

    def test_heal_notice_is_sent_then_resolved(self):
        import sys
        fake = mock.MagicMock()
        with mock.patch.dict(sys.modules, {"notify": fake}):
            serve_guard._notify_se_healed("Serve 配置已自动重建（5 条）", check="serve-config-healed")
        fake.send.assert_called_once_with("unit-mac-03", "serve-config-healed", "info",
                                          "Serve 配置已自动重建（5 条）")
        fake.resolve.assert_called_once_with("unit-mac-03", "serve-config-healed")
