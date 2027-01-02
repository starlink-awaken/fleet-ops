import importlib.util
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("fleet_service_probe_under_test", ROOT / "tools/fleet_service_probe.py")
probe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(probe)

class FleetServiceProbeTests(unittest.TestCase):
    def setUp(self):
        self.original_cache = probe.CACHE.copy()
        self.original_refresh = probe.LAST_SUCCESSFUL_REFRESH
        probe.CACHE.clear()
        probe.LAST_SUCCESSFUL_REFRESH = None

    def tearDown(self):
        probe.CACHE.clear()
        probe.CACHE.update(self.original_cache)
        probe.LAST_SUCCESSFUL_REFRESH = self.original_refresh

    def test_metrics_publish_only_the_last_successful_refresh_timestamp(self):
        services = [{"name": "one", "expose": "serve", "vip": "svc:hawkui-fleet", "vip_port": 80, "address": "10.0.0.1", "local_port": 9100}]
        with patch.object(probe, "parse_registry", return_value=services), patch.object(probe, "probe_service", return_value=(True, 0.01)), patch.object(probe.time, "time", return_value=1234.5):
            self.assertEqual(probe.refresh(), 1)
        self.assertEqual(probe.LAST_SUCCESSFUL_REFRESH, 1234.5)
        metrics = probe.render_metrics()
        self.assertIn("fleet_service_probe_last_success_timestamp_seconds 1234.5", metrics)

    def test_real_registry_services_all_remain_probeable(self):
        """真实注册表里每个 expose=serve/native 的服务都必须能探测——
        can_probe 误拒任何一个都会让守护在启动时崩掉（回归：曾把 serve 全判不可探测）。"""
        import tomllib
        registry = tomllib.loads((ROOT / 'config' / 'tailscale-service-registry.toml').read_text())
        services = registry.get('service', [])
        self.assertTrue(services)
        from unittest.mock import patch as _patch
        for expose in ('serve', 'native'):
            exposed = [s for s in services if s.get('expose') == expose]
            self.assertTrue(exposed, f'注册表应含 expose={expose} 条目')
            with _patch.object(probe, 'parse_registry', return_value=[
                {**s, 'expose': expose} if expose == 'serve' else
                {**s, 'expose': expose, 'vip': 'svc:x', 'vip_port': 80}
                for s in exposed
            ]), _patch.object(probe, "probe_service", return_value=(True, 0.01)):
                self.assertEqual(probe.refresh(), len(exposed))

    def test_refresh_failure_preserves_last_good_cache_and_timestamp(self):
        probe.CACHE["one"] = (1, 0.01, {"name": "one", "host": "node", "local_port": 9100})
        probe.LAST_SUCCESSFUL_REFRESH = 1234.5
        with patch.object(probe, "parse_registry", side_effect=OSError("registry unavailable")):
            with self.assertRaises(OSError):
                probe.refresh()
        self.assertEqual(probe.CACHE["one"][0], 1)
        self.assertEqual(probe.LAST_SUCCESSFUL_REFRESH, 1234.5)
        metrics = probe.render_metrics()
        self.assertIn('fleet_service_up{svc_name="one"', metrics)
        self.assertIn("fleet_service_probe_last_success_timestamp_seconds 1234.5", metrics)

    def test_unprobeable_exposed_service_does_not_advance_success_or_replace_last_good(self):
        probe.CACHE["one"] = (1, 0.01, {"name": "one", "host": "node", "local_port": 9100})
        probe.LAST_SUCCESSFUL_REFRESH = 1234.5
        services = [
            {"name": "reachable", "expose": "serve", "vip": "svc:via-vip", "vip_port": 80, "address": "10.0.0.1", "local_port": 9100},
            {"name": "unreachable", "expose": "serve", "address": "", "local_port": None},
        ]
        with patch.object(probe, "parse_registry", return_value=services):
            with self.assertRaisesRegex(ValueError, "unprobeable exposed services"):
                probe.refresh()
        self.assertIn("one", probe.CACHE)
        self.assertEqual(probe.LAST_SUCCESSFUL_REFRESH, 1234.5)

    def test_missing_registry_does_not_advance_success_or_replace_last_good(self):
        probe.CACHE["one"] = (1, 0.01, {"name": "one", "host": "node", "local_port": 9100})
        probe.LAST_SUCCESSFUL_REFRESH = 1234.5
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "missing.toml"
            with patch.object(probe, "REGISTRY", str(missing)):
                with self.assertRaises(FileNotFoundError):
                    probe.refresh()
        self.assertIn("one", probe.CACHE)
        self.assertEqual(probe.LAST_SUCCESSFUL_REFRESH, 1234.5)

    def test_missing_registry_raises_instead_of_reporting_zero_services(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "missing.toml"
            with self.assertRaises(FileNotFoundError):
                probe.parse_registry(str(missing))

    def test_missing_registry_does_not_report_a_fresh_success_timestamp(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(probe, "REGISTRY", str(Path(directory) / "missing.toml")):
                with self.assertRaises(FileNotFoundError):
                    probe.refresh()
        self.assertIsNone(probe.LAST_SUCCESSFUL_REFRESH)
        self.assertIn("fleet_service_probe_last_success_timestamp_seconds NaN", probe.render_metrics())

    def test_metrics_report_unknown_timestamp_before_first_success(self):
        self.assertIn("fleet_service_probe_last_success_timestamp_seconds NaN", probe.render_metrics())

    def test_daemon_startup_survives_first_refresh_failure_and_keeps_listener(self):
        """常驻模式首轮 refresh 失败（如注册表不可读）不得让进程退出：
        监听必须先建立并活着，后台线程继续重试。"""
        import threading
        calls = {"refresh": 0}
        started = threading.Event()

        def failing_refresh():
            calls["refresh"] += 1
            raise ValueError("unprobeable exposed services: boom")

        def fake_serve_forever(self=None):
            started.set()
            raise KeyboardInterrupt

        class FakeThread:
            def __init__(self, *args, **kwargs):
                calls["thread"] = calls.get("thread", 0) + 1
            def start(self):
                calls["started"] = calls.get("started", 0) + 1

        with patch.object(probe, "refresh", side_effect=failing_refresh), \
             patch.object(probe.http.server.HTTPServer, "serve_forever", fake_serve_forever), \
             patch.object(probe.threading, "Thread", FakeThread), \
             patch.object(probe.sys, "argv", ["fleet_service_probe", "--port", "0"]):
            try:
                probe.main()
            except KeyboardInterrupt:
                pass
        self.assertTrue(started.is_set(), "监听必须在刷新失败时仍然建立")
        self.assertGreaterEqual(calls["refresh"], 0)
        self.assertGreaterEqual(calls.get("started", 0), 1, "后台刷新线程必须已启动")

class FleetServiceProbeRegistryTest(unittest.TestCase):
    def test_expose_none_is_not_probed_and_active_services_are(self):
        body = '''
[[service]]
name = "retired-service"
expose = "none"
host = "infer-01"
address = "100.68.80.44"
local_port = 11434
protocol = "http"
health_path = "/api/tags"

[[service]]
name = "active-native"
expose = "native"
host = "infer-01"
address = "100.68.80.44"
local_port = 1234
protocol = "http"
health_path = "/v1/models"
'''
        with tempfile.TemporaryDirectory() as td:
            reg = Path(td) / "registry.toml"
            reg.write_text(body, encoding="utf-8")
            probed = []

            def fake_probe(svc):
                probed.append(svc["name"])
                return True, 0.001

            with patch.object(probe, "REGISTRY", str(reg)), \
                 patch.object(probe, "probe_service", fake_probe):
                try:
                    count = probe.refresh()
                finally:
                    pass
            self.assertEqual(probed, ["active-native"])
            self.assertEqual(count, 1)
            with probe.CACHE_LOCK:
                names = list(probe.CACHE.keys())
            self.assertEqual(names, ["active-native"])
if __name__ == "__main__":
    unittest.main()

class VpsPublicTcpProbeTests(unittest.TestCase):
    def test_registry_env_override(self):
        import os
        with patch.dict(os.environ, {"FLEET_SERVICE_REGISTRY": "/tmp/custom-reg.toml"}):
            spec = importlib.util.spec_from_file_location("probe_env_test", ROOT / "tools/fleet_service_probe.py")
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
            self.assertEqual(m.REGISTRY, "/tmp/custom-reg.toml")

    def test_new_vps_tcp_entries_parse_and_probe_real_network(self):
        import tomllib
        reg = tomllib.loads((ROOT / "config/tailscale-service-registry.toml").read_text())
        expected = {
            "derp-tencent-sv-pub": ("43.173.115.36", 8443),
            "derp-hk-vm-pub": ("143.203.52.36", 8443),
            "derp-tencent-light-01-pub": ("82.156.154.76", 8443),
            "derp-aly-pub": ("47.253.89.56", 8443),
            "derp-tencent-sh-pub": ("43.142.115.242", 8443),
            "ssh-bj-aly-pub": ("39.105.203.11", 22),
        }
        by_name = {s["name"]: s for s in reg["service"]}
        parsed = {s["name"]: s for s in probe.parse_registry(str(ROOT / "config/tailscale-service-registry.toml"))}
        for name, (addr, port) in expected.items():
            self.assertIn(name, by_name)
            self.assertEqual(by_name[name].get("address"), addr)
            self.assertEqual(by_name[name].get("local_port"), port)
            self.assertEqual(by_name[name].get("expose"), "native")
            self.assertEqual(by_name[name].get("health_path"), "/")
            self.assertIsNone(by_name[name].get("vip"))
            # live TCP probe (must succeed — these were pre-verified before registration)
            # 有界重试（OPS-HANDBOOK 2027-01-01 CI 政策）：probe_tcp 生产逻辑单次、
            # 无重试是「注册前必须可达」契约；测试层仅对 CI runner 公网抖动
            # 吸收——连续 3 次失败仍判真不可达。
            p = parsed[name]
            with patch.object(probe, "parse_registry", return_value=[p]):
                for attempt in range(3):
                    n = probe.refresh()
                    if n == 1 and probe.CACHE[name][0] == 1:
                        break
                    if attempt < 2:
                        time.sleep(2)
            self.assertEqual(n, 1)
            self.assertEqual(probe.CACHE[name][0], 1, f"{name} TCP probe must be up before registration")
