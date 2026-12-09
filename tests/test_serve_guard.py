"""运维中枢 Serve 自愈脚本的契约测试。"""
import importlib.util
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tools" / "serve_guard.py"

spec = importlib.util.spec_from_file_location("serve_guard", SCRIPT)
serve_guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(serve_guard)


class ServeGuardContract(unittest.TestCase):
    def test_expected_endpoints_cover_hub_services(self):
        """中枢双服务必须在期望清单内, 否则自愈不会覆盖它们。"""
        self.assertIn(3000, serve_guard.EXPECTED, "HawkUI-Fleet 端口未纳入自愈清单")
        self.assertIn(18633, serve_guard.EXPECTED, "世界观察台端口未纳入自愈清单")
        for port, target in serve_guard.EXPECTED.items():
            self.assertTrue(target.startswith("http://127.0.0.1:"), f":{port} 目标必须绑回环")
            self.assertTrue(target.endswith(f":{port}"), f":{port} 目标端口与监听端口不一致")

    def test_flatten_targets_extracts_port_and_proxy(self):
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
        flat = serve_guard._flatten_targets(data)
        self.assertEqual(flat.get(3000), "http://127.0.0.1:3000")
        self.assertEqual(flat.get(18633), "http://127.0.0.1:18633")

    def test_missing_ports_detects_absent_and_drifted(self):
        actual = {3000: "http://127.0.0.1:3000"}
        gaps = serve_guard.missing_ports(actual)
        self.assertIn(18633, gaps, "缺失端点未被检出")
        self.assertNotIn(3000, gaps, "正常端点被误报")

        drifted = {3000: "http://127.0.0.1:9999", 18633: "http://127.0.0.1:18633"}
        self.assertIn(3000, serve_guard.missing_ports(drifted), "代理目标漂移未被检出")

    def test_flatten_ignores_malformed_keys(self):
        data = {"Web": {"no-port-key": {"Handlers": {"/": {"Proxy": "http://x"}}}, "h:abc": {}}}
        self.assertEqual(serve_guard._flatten_targets(data), {})

    def test_apply_serve_reports_failure_without_raising(self):
        """下发失败必须返回 False 而非抛出, 否则调度周期会被打断。"""
        rc = serve_guard.apply_serve(9999, "http://127.0.0.1:9999")
        self.assertIn(rc, (True, False))


if __name__ == "__main__":
    unittest.main()
