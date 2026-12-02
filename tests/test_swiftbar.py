import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

PLUGIN = Path(__file__).resolve().parent.parent / "swiftbar" / "fleet.1m.py"


def load_plugin(host: str, hub: str, cfg=None):
    cfg = tempfile.mkdtemp() if cfg is None else cfg
    Path(cfg, "host").write_text(host)
    if hub:
        Path(cfg, "hub").write_text(hub)
    os.environ["FLEET_OPS_CONFIG"] = str(cfg)
    os.environ.pop("FLEET_OPS_HOST", None)
    spec = importlib.util.spec_from_file_location("fleet_plugin", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class PluginActions(unittest.TestCase):
    def tearDown(self):
        os.environ.pop("FLEET_OPS_CONFIG", None)

    def test_non_hub_runs_actions_on_hub_over_ssh(self):
        line = load_plugin("studio-01", "mini-ts").action("静音", "notify.py", "silence", "a/b", "--for", "1h")
        self.assertIn("bash=/usr/bin/ssh", line)
        self.assertIn("mini-ts", line)
        self.assertIn("tools/notify.py silence a/b --for 1h", line)

    def test_hub_runs_actions_locally(self):
        line = load_plugin("control-01", "control-01").action("采集", "collect.py", "--notify")
        self.assertNotIn("/usr/bin/ssh", line)
        self.assertIn("collect.py", line)

    def test_no_hub_configured_runs_locally(self):
        line = load_plugin("studio-01", "").action("采集", "collect.py")
        self.assertNotIn("/usr/bin/ssh", line)

    def test_remote_args_are_shell_quoted(self):
        line = load_plugin("studio-01", "mini-ts").action("x", "notify.py", "silence", "a b; rm -rf /")
        self.assertIn("'a b; rm -rf /'", line.replace('"', "'"))


class PluginRendering(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        conf = self.root / "conf"
        conf.mkdir()
        with patch.dict(os.environ):
            self.plugin = load_plugin("control-01", "control-01", conf)
        self.plugin.REPO = self.root
        self.plugin.STATE = self.root / "state"
        self.plugin.STATE.mkdir()
        (self.root / "generated").mkdir()
        (self.plugin.STATE / "state.json").write_text(json.dumps({
            "ts": 100,
            "hosts": {
                "ops": {"zone": "lab", "tier": "active", "state": "up",
                        "node_types": ["spoofed"]},
                "network": {"zone": "lab", "tier": "active", "state": "down",
                            "node_types": ["spoofed"]},
            },
        }))

    def render(self, projection, now=100, health=None):
        (self.root / "generated" / "nodes.json").write_text(json.dumps(projection))
        output = io.StringIO()
        with patch.object(self.plugin, "hawkui_custom_alerts", return_value=[]), \
             patch.object(self.plugin, "hawkui_service_health", return_value=health or {}) as reader, \
             patch.object(self.plugin.time, "time", return_value=now), \
             redirect_stdout(output):
            self.plugin.main()
        self.health_reads = reader.call_count
        return output.getvalue().splitlines()

    def test_summary_distinguishes_failed_skipped_and_unknown(self):
        hosts = {
            "good": {"state": "up", "cpu_used_pct": 12},
            "timeout": {"state": "down", "observation_result": "timeout", "reason": "SSH 超时"},
            "noaccess": {"state": "noaccess", "reason": "认证失败"},
            "skipped": {"state": "skipped", "reason": "未配置 SSH"},
            "unknown": {},
        }
        (self.plugin.STATE / "state.json").write_text(json.dumps({
            "ts": 100,
            "hosts": {key: {"tier": "active", "zone": "lab", **record} for key, record in hosts.items()},
        }))
        lines = self.render({})
        summary = "在线 1/5 · 探测失败 2 · 跳过 1 · 未知 1"
        self.assertTrue(any(line.startswith(f"📊 {summary} · 文件更新 ") for line in lines))
        self.assertIn(f"实验网  {summary} · cpu均值12% | size=11 color=gray", lines)
        for detail in ("采集超时", "无法采集", "已跳过", "状态未知", "--未配置 SSH"):
            self.assertTrue(any(detail in line for line in lines), detail)

    def test_stale_summary_labels_zone_counts_as_previous(self):
        lines = self.render({}, now=5000)
        self.assertTrue(any(line.startswith("⚠️ 状态文件已过期") for line in lines))
        self.assertFalse(any(line.startswith("📊 在线 ") for line in lines))
        self.assertTrue(any(line.startswith("实验网  上次状态 · 在线 1/2 · 探测失败 1 · 跳过 0") for line in lines))

    def set_center_samples(self, **snapshot):
        (self.plugin.STATE / "state.json").write_text(json.dumps({
            "collector": "control-01",
            "ts": 1000,
            "hosts": {
                host: {"zone": "lab", "tier": "active", "state": "up", "observed_at": observed}
                for host, observed in (("infra-ops-01", 995), ("infra-net-01", 99), ("exec-host-01", 996))
            },
            **snapshot,
        }))

    def test_centers_preview_reads_once_and_separates_host_from_service_freshness(self):
        self.set_center_samples(collection_scope="partial", selected_host_ids=["exec-host-01"])
        health = {
            "state": "FRESH",
            "age_seconds": 12,
            "summary_available": False,
            "shadow_coverage": {
                "state": "DEGRADED",
                "age_seconds": 7,
                "hosts": {"infra-ops-01": {"pair_state": "PAIRED"}},
            },
            "endpoints": {
                "infra-net-01-coredns": {"status": "PASS", "checks": {"udp": "PASS", "tcp": "PASS"}},
                "infra-net-01-ops-https": {
                    "status": "DEGRADED",
                    "checks": {"https": "TIMEOUT"},
                    "gateway_checks": {"liveness": "PASS", "readiness": "TIMEOUT"},
                },
            },
            "unit_service_health": {
                "state": "FRESH",
                "age_seconds": 8,
                "hosts": {"exec-host-01": {"state": "UP"}},
            },
        }
        lines = self.render({}, now=1000, health=health)
        header = lines.index("三中枢 | size=11 color=gray")
        menu = "\n".join(lines[header:lines.index("---", header)])
        self.assertEqual(self.health_reads, 1)
        self.assertLess(header, next(i for i, line in enumerate(lines) if line.startswith("实验网")))
        for label in ("运维中枢", "网络中枢", "数据中枢 · UM870", "样本 5s前（沿用）",
                      "样本已过期", "采集比对 已配对（7s前）", "DNS 正常（12s前）",
                      "HTTPS 异常（12s前）", "就绪检查 异常", "总览摘要不可用",
                      "PVE 管理 可达（8s前）", "HawkUI"):
            self.assertIn(label, menu)
        self.assertIn("href=http://127.0.0.1:3000", menu)
        for host in ("infra-ops-01", "infra-net-01", "exec-host-01"):
            self.assertIn(f"param2={host} terminal=false refresh=false", menu)

    def test_centers_keep_independent_sections_when_endpoints_stale(self):
        self.set_center_samples()
        lines = self.render({}, now=1000, health={
            "state": "STALE",
            "endpoints": {
                "infra-net-01-coredns": {"status": "PASS"},
                "infra-net-01-ops-https": {"status": "PASS"},
            },
            "shadow_coverage": {
                "state": "FRESH",
                "age_seconds": 6,
                "hosts": {"infra-ops-01": {"pair_state": "PAIRED"}},
            },
            "unit_service_health": {
                "state": "FRESH",
                "age_seconds": 9,
                "hosts": {"exec-host-01": {"state": "UP"}},
            },
        })
        menu = "\n".join(lines)
        self.assertIn("采集比对 已配对（6s前）", menu)
        self.assertIn("DNS 数据已过期 · HTTPS 数据已过期", menu)
        self.assertIn("PVE 管理 可达（9s前）", menu)
        self.assertNotIn("DNS 正常", menu)

    def test_centers_mark_absent_or_unknown_service_values_unavailable(self):
        self.set_center_samples()
        lines = self.render({}, now=1000, health={
            "state": "FRESH",
            "age_seconds": 0,
            "endpoints": {"infra-net-01-coredns": {"status": "PASS | bash=/tmp/injected"}},
            "shadow_coverage": [],
        })
        menu = "\n".join(lines)
        self.assertIn("采集比对 数据不可用", menu)
        self.assertIn("DNS 数据不可用 · HTTPS 数据不可用", menu)
        self.assertIn("PVE 管理 数据不可用", menu)
        self.assertNotIn("/tmp/injected", menu)

    def test_network_pass_requires_its_protocol_checks(self):
        self.set_center_samples()
        lines = self.render({}, now=1000, health={
            "state": "FRESH",
            "age_seconds": 0,
            "endpoints": {
                "infra-net-01-coredns": {"status": "PASS", "checks": {"udp": "PASS"}},
                "infra-net-01-ops-https": {"status": "PASS", "checks": {"address": "PASS"}},
            },
        })
        menu = "\n".join(lines)
        self.assertIn("DNS 数据不可用 · HTTPS 数据不可用", menu)
        self.assertNotIn("DNS 正常", menu)
        self.assertNotIn("HTTPS 正常", menu)

    def test_legacy_menu_does_not_request_center_health(self):
        lines = self.render({})
        self.assertEqual(self.health_reads, 0)
        self.assertFalse(any(line.startswith("三中枢") for line in lines))

    def test_center_service_health_requests_only_loopback_and_bounds_read(self):
        with patch.object(self.plugin, "HTTPConnection") as http:
            connection = http.return_value
            response = connection.getresponse.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b'{"state":"FRESH"}'
            self.assertEqual(self.plugin.hawkui_service_health(), {"state": "FRESH"})
            http.assert_called_once_with("127.0.0.1", 3000, timeout=1)
            connection.request.assert_called_once_with("GET", "/api/service-health")
            response.read.assert_called_once_with(65537)
            connection.close.assert_called_once()

    def test_center_service_health_ignores_timeout_http_errors_and_invalid_body(self):
        for status, body in ((503, b'{"state":"FRESH"}'), (200, b"\xff"), (200, b"[]"),
                             (200, b'{"state":"FRESH"}' + b" " * 65536)):
            with self.subTest(status=status, body_size=len(body)), patch.object(self.plugin, "HTTPConnection") as http:
                response = http.return_value.getresponse.return_value.__enter__.return_value
                response.status = status
                response.read.return_value = body
                self.assertEqual(self.plugin.hawkui_service_health(), {})
        with patch.object(self.plugin, "HTTPConnection") as http:
            http.return_value.getresponse.side_effect = TimeoutError
            self.assertEqual(self.plugin.hawkui_service_health(), {})
            http.return_value.close.assert_called_once()

    def test_labels_add_submenu_lines_without_changing_existing_menu(self):
        nodes = [{"id": "ops", "display_name": "运维中枢"}, {"id": "network"}]
        baseline = self.render({"nodes": nodes})
        nodes[0]["node_types"] = ["management", "compute"]
        nodes[1]["node_types"] = ["network"]
        lines = self.render({
            "nodes": nodes,
            "node_type_labels": {"compute": "算力", "management": "管理", "network": "网络", "spoofed": "伪造"},
        })
        labels = [line for line in lines if line.startswith("--节点类型 ")]
        self.assertEqual(labels, [
            "--节点类型 网络 | size=11 color=gray",
            "--节点类型 管理 · 算力 | size=11 color=gray",
        ])
        self.assertEqual([line for line in lines if line not in labels], baseline)
        for asset, label in zip(("network", "ops"), labels):
            self.assertEqual(lines[lines.index(label) - 1], f"--资产 ID: {asset} | size=11 color=gray")

    def test_unknown_malformed_and_injected_labels_are_ignored(self):
        nodes = [
            {"id": "ops", "node_types": ["compute", "unknown", {}, "piped", "newline", "blank", "compute"]},
            {"id": "network", "node_types": "compute"},
        ]
        labels = {
            "compute": "算力", "piped": "算力 | bash=/tmp/injected",
            "newline": "网络\n--Injected", "blank": "  ",
        }
        lines = self.render({"nodes": nodes, "node_type_labels": labels})
        self.assertEqual(
            [line for line in lines if line.startswith("--节点类型 ")],
            ["--节点类型 算力 | size=11 color=gray"],
        )
        self.assertNotIn("injected", "\n".join(lines).lower())

    def test_missing_or_wrong_taxonomy_keeps_legacy_rendering(self):
        nodes = [{"id": "ops", "node_types": ["compute"]}]
        baseline = self.render({"nodes": [{"id": "ops"}]})
        self.assertEqual(self.render({"nodes": nodes}), baseline)
        self.assertEqual(self.render({"nodes": nodes, "node_type_labels": ["算力"]}), baseline)
        self.assertEqual(self.render({"nodes": None, "node_type_labels": {"compute": "算力"}}), baseline)

    def test_address_line_and_identify_menu_render_safely_for_lab_physical_hosts(self):
        (self.plugin.STATE / "state.json").write_text(json.dumps({
            "ts": 100,
            "collector": "control-01",
            "hosts": {
                "bot-01": {"zone": "lab", "tier": "T2", "state": "up", "observed_at": 100},
                "studio-01": {"zone": "lab", "tier": "T1", "state": "up", "observed_at": 100},
                "vm-code-01": {"zone": "lab", "tier": "T2", "state": "up", "observed_at": 100},
                "unit-nas-01": {"zone": "lab", "tier": "T1", "state": "up", "observed_at": 100},
                "bot-05": {"zone": "lab", "tier": "T2", "state": "down", "observed_at": 100},
                "control-01": {"zone": "home", "tier": "T0", "state": "up", "observed_at": 100},
            },
        }))
        nodes = [
            {"id": "bot-01", "access_name": "unit-bot-01", "zone": "lab", "status": "active",
             "os": "linux", "role": "worker", "tailnet_ip": "100.99.63.14", "lan_ip": "192.168.77.21",
             "node_types": ["bot"]},
            {"id": "studio-01", "access_name": "unit-mac-01", "zone": "lab", "status": "active",
             "os": "macos", "role": "inference", "tailnet_ip": "100.74.244.58", "lan_ip": "192.168.77.222"},
            {"id": "vm-code-01", "access_name": "unit-vm-01", "zone": "lab", "status": "active",
             "os": "linux", "role": "worker", "tailnet_ip": "100.112.151.95", "lan_ip": "192.168.77.11"},
            {"id": "unit-nas-01", "access_name": "unit-nas-01", "zone": "lab", "status": "active",
             "os": "linux", "role": "nas", "lan_ip": "192.168.77.235"},
            {"id": "bot-05", "access_name": "unit-bot-05", "zone": "lab", "status": "active",
             "os": "linux", "role": "worker", "lan_ip": "192.168.77.25"},
            {"id": "control-01", "access_name": "home-mac-01", "zone": "home", "status": "active",
             "os": "macos", "role": "hub", "tailnet_ip": "100.64.110.118", "lan_ip": "bad|injected"},
        ]
        lines = self.render({"nodes": nodes, "node_type_labels": {"bot": "Bot"}})
        menu = "\n".join(lines)
        self.assertEqual(lines[lines.index("--节点类型 Bot | size=11 color=gray") - 1],
                         "--资产 ID: bot-01 | size=11 color=gray")
        self.assertIn("--🌐 TS 100.99.63.14 · LAN 192.168.77.21 | size=11 color=gray", lines)
        self.assertIn("--🌐 TS 100.64.110.118 | size=11 color=gray", lines)
        self.assertIn("--📍 声光寻机 (unit-bot-01) |", menu)
        self.assertIn("--🔊 语音寻机 (unit-mac-01) |", menu)
        self.assertNotIn("寻机 (unit-vm-01)", menu)
        self.assertNotIn("寻机 (unit-nas-01)", menu)
        self.assertNotIn("寻机 (unit-bot-05)", menu)
        self.assertNotIn("injected", menu)


if __name__ == "__main__":
    unittest.main()
