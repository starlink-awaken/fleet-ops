import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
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

    def test_tailnet_discovery_counts_require_fresh_success(self):
        state_file = self.plugin.STATE / "state.json"
        state = json.loads(state_file.read_text())
        row = {
            "source": "infra-ops-01",
            "scope": "tailnet_device_discovery",
            "last_success_at": "1970-01-01T00:01:30+00:00",
            "counts": {"present": 28, "inventory_clue": 27, "server_candidate": 0,
                       "mobile_endpoint": 1, "identity_conflict": 0},
        }
        cases = (
            ("ok", "1970-01-01T00:01:41+00:00", "样本有效", True),
            ("ok", "1970-01-01T00:01:40+00:00", "样本已过期", False),
            ("error", "1970-01-01T00:01:41+00:00", "读取失败", False),
            ("unavailable", "1970-01-01T00:01:41+00:00", "暂未取得样本", False),
        )
        for status, expiry, label, show_counts in cases:
            with self.subTest(status=status, expiry=expiry):
                state["hosts"]["infra-ops-01"] = {
                    "tailnet_device_discovery": dict(row, status=status, fresh_until=expiry),
                }
                state_file.write_text(json.dumps(state))
                menu = "\n".join(self.render({}))
                self.assertIn("Tailnet 设备发现", menu)
                self.assertIn(f"--{label} · 最近有效样本", menu)
                self.assertEqual("发现 28 台 · 清单匹配 27 台" in menu, show_counts)
                self.assertEqual("移动终端 1 台" in menu, show_counts)

    @staticmethod
    def remote_summary(path):
        result = {
            "source": "unit-mac-03", "access_path": path, "inventory_hosts": 37,
            "maintenance": {"PASS": 10, "PENDING": 20, "BLOCKED": 6, "INVALID": 1},
        }
        if path != "m4-ssh":
            result.update(sampled_hosts=36, active_alerts=8, observed_at=80.5)
        return result

    def render_remote_summary(self, *, payload=b"", returncode=0, error=None):
        (self.plugin.CONF / "swiftbar-mode").write_text("remote-summary\n")
        if returncode != 0:
            error = ValueError("raw error")
        with patch.object(self.plugin, "capture_remote_summary", return_value=payload,
                          side_effect=error) as runner, \
             patch.object(self.plugin, "load", side_effect=AssertionError("unexpected local state read")), \
             patch.object(self.plugin, "action", side_effect=AssertionError("unexpected action menu")):
            lines = self.render({})
        self.assertEqual(self.health_reads, 0)
        runner.assert_called_once()
        args, kwargs = runner.call_args
        self.assertEqual(args, ([str(Path.home() / ".local/bin/fleet-ops-summary")], 38))
        self.assertEqual(kwargs, {})
        result = "\n".join(lines)
        self.assertNotIn("bash=", result)
        return result

    def test_remote_summary_b_shows_verified_sampling_and_counts(self):
        report = self.remote_summary("b-https")
        result = self.render_remote_summary(payload=json.dumps(report).encode())
        for expected in ("unit-mac-03", "b-https", "采样 36/37", "样本 19s前",
                         "活跃告警 8", "待验 20", "受阻 6", "无效 1"):
            self.assertIn(expected, result)

    def test_remote_summary_m4_preserves_four_field_contract(self):
        report = self.remote_summary("m4-ssh")
        report["a_ssh_failure"] = "never display | bash=/tmp/invalid"
        result = self.render_remote_summary(payload=json.dumps(report).encode())
        for expected in ("unit-mac-03", "m4-ssh", "资产 37", "通过 10"):
            self.assertIn(expected, result)
        for unsupported in ("活跃告警", "采样", "样本", "never display"):
            self.assertNotIn(unsupported, result)

    def test_remote_summary_a_paths_use_the_sampling_contract(self):
        for path in ("a-https", "a-ssh"):
            with self.subTest(path=path):
                report = self.remote_summary(path)
                report["primary_failure"] = "primary-timeout"
                result = self.render_remote_summary(payload=json.dumps(report).encode())
                self.assertIn(path, result)
                self.assertIn("采样 36/37", result)
                self.assertNotIn("primary-timeout", result)

    def test_remote_summary_rejects_bad_input_without_leaking_output(self):
        good = self.remote_summary("b-https")
        for payload in (
            b"{raw api output", b"[]", b"\xff", b" " * 8193,
            json.dumps(dict(good, source="raw api output")).encode(),
            json.dumps(dict(good, access_path="b-office-lan-https")).encode(),
            json.dumps(dict(good, inventory_hosts=38)).encode(),
            json.dumps(dict(good, active_alerts=True)).encode(),
            json.dumps(dict(good, observed_at=float("nan"))).encode(),
            json.dumps(dict(good, observed_at=131)).encode(),
            json.dumps(dict(good, sampled_hosts=38)).encode(),
        ):
            with self.subTest(payload=payload[:100]):
                result = self.render_remote_summary(payload=payload)
                self.assertIn("远程摘要不可用", result)
                self.assertNotIn("raw api output", result)

    def test_remote_summary_command_errors_do_not_fall_back_to_local_data(self):
        for returncode, error in (
            (2, None), (-9, None),
            (0, subprocess.TimeoutExpired("/raw error path", 38, output=b"raw error")),
            (0, PermissionError("raw error")),
        ):
            with self.subTest(returncode=returncode, error=error):
                result = self.render_remote_summary(
                    payload=b"raw error", returncode=returncode, error=error)
                self.assertIn("远程摘要不可用", result)
                self.assertNotIn("raw error", result)

    def test_remote_summary_capture_stops_on_oversize_without_waiting_for_eof(self):
        command = [sys.executable, "-c",
                   "import os,time; os.write(1, b'x' * 8193); time.sleep(60)"]
        chunks = []
        read = os.read

        def measured_read(fd, size):
            chunk = read(fd, size)
            chunks.append(len(chunk))
            return chunk

        started = time.monotonic()
        with patch.object(self.plugin.os, "read", side_effect=measured_read):
            with self.assertRaises(ValueError):
                self.plugin.capture_remote_summary(command, 4)
        # Popen may itself read an empty launch-status pipe, which does not add bytes.
        self.assertEqual(sum(chunks), 8193)
        self.assertLess(time.monotonic() - started, 4)

    def test_remote_summary_capture_times_out_and_reaps_reader(self):
        command = [sys.executable, "-c", "import time; time.sleep(60)"]
        launched = []
        real_popen = subprocess.Popen

        def record_child(*args, **kwargs):
            process = real_popen(*args, **kwargs)
            launched.append(process)
            return process

        started = time.monotonic()
        with patch.object(self.plugin.subprocess, "Popen", side_effect=record_child) as popen:
            with self.assertRaises(subprocess.TimeoutExpired):
                self.plugin.capture_remote_summary(command, 0.15)
        popen.assert_called_once_with(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL, start_new_session=True)
        self.assertIsNotNone(launched[0].returncode)
        self.assertTrue(launched[0].stdout.closed)
        self.assertLess(time.monotonic() - started, 3)

    def test_remote_summary_capture_rejects_nonzero_exit_with_output(self):
        command = [sys.executable, "-c", "import sys; print('ignored'); sys.exit(2)"]
        with self.assertRaises(ValueError):
            self.plugin.capture_remote_summary(command, 2)

    def test_remote_summary_is_explicit_and_default_keeps_local_menu(self):
        for mode in (None, "REMOTE-SUMMARY", "remote-summary --extra"):
            with self.subTest(mode=mode):
                if mode is not None:
                    (self.plugin.CONF / "swiftbar-mode").write_text(mode + "\n")
                with patch("subprocess.Popen", side_effect=AssertionError("unexpected remote invocation")):
                    lines = "\n".join(self.render({}))
                self.assertIn("在线 1/2", lines)
                self.assertIn("bash=", lines)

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

    def render_v6(self, snapshot, now=100):
        (self.plugin.STATE / "v6_exposure.json").write_text(json.dumps(snapshot))
        return "\n".join(self.render({}, now=now))

    @staticmethod
    def v6_snapshot(port_state):
        vantages = ["left", "right"]
        status = {"closed": "CLOSED", "open": "EXPOSED", "unknown": "UNKNOWN"}[port_state]
        complete = port_state != "unknown"
        return {
            "ts": 90, "status": status, "ports": [443], "required_vantages": vantages,
            "vantages": vantages.copy(), "results": {"control-01": {"443": port_state}},
            "coverage": {
                "control-01": {
                    "status": status, "complete": complete, "expected": 2,
                    "observed": 2 if complete else 0,
                    "vantages": {name: {"443": port_state} for name in vantages},
                },
            },
        }

    def test_v6_unknown_cannot_look_closed(self):
        lines = self.render_v6(self.v6_snapshot("unknown"))
        self.assertIn("入站状态未知", lines)
        self.assertNotIn("入站样本关闭", lines)

    def test_v6_fresh_closed_requires_consistent_full_coverage(self):
        snapshot = self.v6_snapshot("closed")
        self.assertIn("入站样本关闭（已探测 1 台 · 每台 1 个端口", self.render_v6(snapshot))
        snapshot["vantages"].pop()
        self.assertIn("入站状态未知", self.render_v6(snapshot))
        snapshot["vantages"].append("right")
        snapshot["coverage"]["control-01"]["vantages"]["right"]["443"] = "unknown"
        lines = self.render_v6(snapshot)
        self.assertIn("入站状态未知", lines)
        self.assertNotIn("入站样本关闭", lines)

    def test_v6_stale_closed_cannot_look_current(self):
        lines = self.render_v6(self.v6_snapshot("closed"), now=90 + 7201)
        self.assertIn("入站样本已过期", lines)
        self.assertNotIn("入站样本关闭", lines)

    def test_v6_open_is_visible_with_partial_or_stale_coverage(self):
        snapshot = self.v6_snapshot("open")
        snapshot["vantages"].pop()
        row = snapshot["coverage"]["control-01"]
        row.update(complete=False, observed=1)
        row["vantages"]["right"]["443"] = "unknown"
        self.assertIn("入站暴露", self.render_v6(snapshot))
        self.assertIn("上次入站暴露", self.render_v6(snapshot, now=90 + 7201))

    def test_v6_legacy_and_invalid_snapshots_do_not_claim_closed_or_crash(self):
        for snapshot in (
            ["invalid"],
            {"ts": 90, "results": {"control-01": {"443": "closed"}}},
            {"ts": "bad", "results": {"control-01": ["invalid"], "bad|key": {"43": "open"}}},
            dict(self.v6_snapshot("closed"), ts=101),
            dict(self.v6_snapshot("closed"), ts=float("nan")),
        ):
            with self.subTest(snapshot=snapshot):
                lines = self.render_v6(snapshot)
                self.assertIn("入站状态未知", lines)
                self.assertNotIn("入站样本关闭", lines)
                self.assertNotIn("bad|key", lines)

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
             "os": "macos", "role": "inference", "tailnet_ip": "100.85.78.34", "lan_ip": "192.168.77.202"},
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
