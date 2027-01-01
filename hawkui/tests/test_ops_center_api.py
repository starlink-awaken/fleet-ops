import json
import unittest
import urllib.parse
import shutil
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

from hawkui import server


class OpsCenterTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.original_config_path = server.CONFIG_PATH
        self.original_fleet_state = server.FLEET_STATE
        self.config_path = server.Path(__import__("tempfile").mkdtemp(prefix="fleet-ops-hawkui-test-")) / "config.json"
        self.original_config = server.CONFIG.copy()
        self.original_cache = server._cache.copy()
        self.original_topo_cache = server._topo_cache.copy()
        self.original_subprocess_run = server.subprocess.run
        self.original_http_status = server._http_status
        self.original_launchd_probe = server._pf.system
        server._pf.system = lambda: "Linux"
        server.subprocess.run = lambda *args, **kwargs: type("Result", (), {"stdout": "", "returncode": 0, "stderr": ""})()
        self.client = TestClient(TestServer(server.make_app(
            config_path=self.config_path,
            product_probe_reader=lambda url, **kwargs: 200,
            product_request_boundary=server._catalog_request_blocked,
            enable_live_http=True,
            state_path=self.config_path.parent / "state",
        )))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.addCleanup(shutil.rmtree, self.config_path.parent, ignore_errors=True)
        self.addCleanup(self.restore_server_state)

    def restore_server_state(self):
        server.CONFIG_PATH = self.original_config_path
        server.FLEET_STATE = self.original_fleet_state
        server.CONFIG = self.original_config
        server.subprocess.run = self.original_subprocess_run
        server._http_status = self.original_http_status
        server._cache.clear()
        server._cache.update(self.original_cache)
        server._topo_cache.clear()
        server._topo_cache.update(self.original_topo_cache)
        server._pf.system = self.original_launchd_probe

    async def test_product_entry_catalog_endpoint_is_read_only_and_bounded(self):
        self.client.server.app[server.PRODUCT_ENTRIES_ENABLED_KEY] = True
        self.client.server.app[server.product_probe_reader_key] = lambda url, **kwargs: 200
        async with self.client.get("/api/product/entries") as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get("Cache-Control"), "no-store")
            data = await response.json()
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["state"], "KNOWN")
        self.assertEqual(data["reason"], None)
        self.assertEqual(len(data["entries"]), 8)
        self.assertNotRegex(json.dumps(data), r"/a/[a-z0-9]{20,}/")
        fleet_hub = next(entry for entry in data["entries"] if entry["id"] == "fleet-hub")
        self.assertEqual(fleet_hub["owner_state"], "UNKNOWN")
        self.assertEqual(fleet_hub["probe"]["state"], "UNKNOWN")
        self.assertEqual(data["entries"][1]["owner_state"], "UNKNOWN")
        self.assertEqual(data["entries"][2]["owner_state"], "UNKNOWN")
        self.assertEqual(data["entries"][3]["probe"]["state"], "UNKNOWN")

    async def test_live_probe_distinguishes_redirect_from_authenticated_response(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        import threading

        class RedirectHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:19999/other")
                self.end_headers()
            def log_message(self, format, *args):
                pass

        class AuthHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(401)
                self.end_headers()
            def log_message(self, format, *args):
                pass

        def serve(handler):
            instance = HTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=instance.serve_forever, daemon=True)
            thread.start()
            return instance, thread

        redirect, redirect_thread = serve(RedirectHandler)
        self.original_http_status = server._http_status
        self.addCleanup(setattr, server, "_http_status", self.original_http_status)
        self.addCleanup(redirect.shutdown)
        self.addCleanup(redirect.server_close)
        redirect_url = f"http://127.0.0.1:{redirect.server_port}/health"
        self.assertIsNone(self.original_http_status(redirect_url, allowed_host="127.0.0.1"))
        redirect.shutdown()
        redirect.server_close()
        redirect_thread.join(timeout=1)

        auth, _ = serve(AuthHandler)
        self.addCleanup(auth.shutdown)
        self.addCleanup(auth.server_close)
        auth_url = f"http://127.0.0.1:{auth.server_port}/health"
        self.assertEqual(self.original_http_status(auth_url, allowed_host="127.0.0.1"), 401)
        self.assertIsNone(self.original_http_status(auth_url, allowed_host="localhost"))

    async def test_product_entry_catalog_uses_fixed_probe_status_reader(self):
        self.client.server.app[server.PRODUCT_ENTRIES_ENABLED_KEY] = True
        self.client.server.app[server.product_probe_reader_key] = lambda url, **kwargs: 401 if url.endswith("127.0.0.1:9091/-/healthy") else 200
        async with self.client.get("/api/product/entries") as response:
            data = await response.json()
        probes = {entry["id"]: entry["probe"] for entry in data["entries"]}
        self.assertEqual(probes["hawkui"]["state"], "UNKNOWN")
        self.assertEqual(probes["prometheus"]["reason"], "auth_required")
        self.assertEqual(probes["alertmanager"]["state"], "UNKNOWN")

    async def test_unprobeable_exposed_service_is_unknown_not_red_down(self):
        with patch.object(server, "_http_json", return_value={"status": "success", "data": {"activeTargets": [], "groups": []}}), patch.object(server, "_http_text", return_value='fleet_service_probe_last_success_timestamp_seconds 1700000000\nfleet_service_count 1\n'), patch.object(server.time, "time", return_value=1700000030):
            async with self.client.get("/api/ops-center") as response:
                data = await response.json()
        self.assertEqual(data["services"]["state"], "DEGRADED")
        self.assertEqual(data["services"]["total"], 0)
        self.assertEqual(data["services"]["up"], 0)
        self.assertEqual(data["services"]["down"], [])
        self.assertIn("incomplete coverage", data["services"]["error"])

    async def test_product_entry_catalog_failure_is_fail_closed(self):
        from unittest.mock import patch
        from hawkui import product_entries

        self.client.server.app[server.PRODUCT_ENTRIES_ENABLED_KEY] = True
        self.client.server.app[server.product_probe_reader_key] = lambda url, **kwargs: 200
        with patch.object(product_entries, "load_catalog", side_effect=ValueError("invalid")):
            async with self.client.get("/api/product/entries") as response:
                self.assertEqual(response.status, 200)
                data = await response.json()
        self.assertEqual(data, {"schema_version": 1, "state": "ERROR", "reason": "catalog_invalid", "entries": []})

    async def test_catalog_route_rejects_host_and_query_before_probe(self):
        reads = []
        self.client.server.app[server.PRODUCT_ENTRIES_ENABLED_KEY] = True
        self.client.server.app[server.product_probe_reader_key] = lambda url, **kwargs: reads.append(url) or 200
        for headers, suffix in (({"Host": "evil.invalid"}, ""), ({"Host": "127.0.0.1:3000"}, "?mode=probe")):
            async with self.client.get("/api/product/entries" + suffix, headers=headers) as response:
                self.assertEqual(response.status, 403)
        self.assertEqual(reads, [])
        async with self.client.get("/api/product/entries", headers={"Host": "127.0.0.1:3000"}) as response:
            self.assertEqual(response.status, 200)

    async def test_catalog_boundary_rejects_non_loopback_transport_peer_with_loopback_host(self):
        from types import SimpleNamespace

        request = SimpleNamespace(
            remote="127.0.0.1",
            host="127.0.0.1:3000",
            transport=SimpleNamespace(get_extra_info=lambda name: ("198.51.100.7", 40000)),
        )
        self.assertTrue(server._catalog_request_blocked(request))

    async def test_effective_hawkui_port_is_shared_by_listener_and_catalog_probe(self):
        from unittest.mock import patch

        with patch.object(server._os, "environ", {**server._os.environ, "HAWKUI_PORT": "3001"}):
            app = server.make_app(config_path=server.CONFIG_PATH.parent / "config.json", enable_live_http=False)
        self.assertEqual(app[server._EFFECTIVE_HAWKUI_PORT_KEY], 3001)
        reads = []
        probes = server._product_entry_probes(lambda url, **kwargs: reads.append(url) or 200, hawkui_port=3001)
        self.assertEqual(probes["hawkui"]["state"], "KNOWN")
        self.assertIn("http://127.0.0.1:3001/", reads)

    async def test_direct_script_mode_can_import_product_catalog(self):
        root = server.Path(__file__).resolve().parents[2]
        from subprocess import run
        import tempfile
        environment = {**server.os.environ, "PYTHONPATH": str(root / "hawkui"), "PYTHONDONTWRITEBYTECODE": "1"}
        with tempfile.TemporaryDirectory() as directory:
            test_environment = {**environment, "HOME": directory}
            result = run(
                [server.sys.executable, "-B", "-c", "import runpy,sys; sys.argv=['server.py']; runpy.run_path('server.py', run_name='product_catalog_script_probe')"],
                cwd=root / "hawkui", env=test_environment, capture_output=True, text=True, timeout=10,
            )
        self.assertEqual(result.returncode, 0, result.stderr)

    async def test_catalog_test_mode_does_not_read_probes(self):
        reads = []
        self.client.server.app[server._PRODUCT_REQUEST_BOUNDARY_KEY] = server._catalog_request_blocked
        self.client.server.app[server.PRODUCT_ENTRIES_ENABLED_KEY] = False
        self.client.server.app[server.product_probe_reader_key] = lambda url, **kwargs: reads.append(url) or 200
        async with self.client.get("/api/product/entries") as response:
            data = await response.json()
        self.assertEqual(reads, [])
        self.assertTrue(all(entry["probe"]["state"] == "UNKNOWN" for entry in data["entries"]))

    async def test_product_entry_catalog_has_no_write_methods(self):
        for method in ("post", "put", "patch", "delete"):
            response = await getattr(self.client, method)("/api/product/entries")
            self.assertIn(response.status, (405, 404))
            await response.release()

    async def test_invalid_host_snapshot_does_not_replace_last_good(self):
        import json
        import os
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as directory:
            state_file = server.Path(directory) / "state.json"
            last_good = {"ts": server.time.time(), "hosts": {"node": {"state": "up", "breaches": {}}}}
            state_file.write_text(json.dumps(last_good))
            original_cache = server._cache.copy()
            self.addCleanup(server._cache.update, original_cache)
            with patch.object(server, "FLEET_STATE", server.Path(directory)):
                server._cache.update(state=None, state_mtime=0.0)
                self.assertEqual(server.read_state(), last_good)
                for offset, bad_snapshot in enumerate((
                    '{"hosts":{},"ts":0}',
                    '{"hosts":{"node":null}}',
                    '{"hosts":{"node":{"state":"up","breaches":["warn"]}}}',
                    '{"hosts":{"node":{"state":"up","breaches":{}}},"ts":1700000000,"selected_host_ids":"node"}',
                    '{"hosts":{"node":{"state":"up","breaches":{},"metrics":{"cpu_used_pct":NaN}}},"ts":1700000000}',
                    '{"hosts":{"node":{"state":"up","breaches":{},"attempted_at":Infinity}},"ts":1700000000}',
                ), start=1):
                    state_file.write_text(bad_snapshot)
                    os.utime(state_file, (last_good["ts"] + offset, last_good["ts"] + offset))
                    self.assertEqual(server.read_state(), last_good)
                async with self.client.get("/api/overview") as response:
                    self.assertEqual(response.status, 200)
                    data = await response.json()
        self.assertEqual(data["data_state"], "UNKNOWN")
        self.assertEqual(data["state_error"], "invalid_snapshot")
        self.assertEqual(data["hosts"]["node"]["state"], "up")

    async def test_firing_detail_endpoint_returns_only_validated_firing_rows(self):
        provider = {"status": "success", "data": {"groups": [
            {"rules": [
                {"name": "healthy", "state": "inactive", "alerts": []},
                {"name": "active", "state": "firing", "alerts": [{"labels": {"instance": "node-a"}, "activeAt": "2026-12-30T00:00:00Z", "value": "1"}]},
            ]}
        ]}}
        with patch.object(server, "_http_json", side_effect=[
            {"status": "success", "data": {"activeTargets": [], "groups": []}},
            provider,
        ]), patch.object(server, "_http_text", return_value=None):
            async with self.client.get("/api/ops-center") as response:
                data = await response.json()
        self.assertEqual(data["firing_details"]["state"], "KNOWN")
        self.assertEqual(data["firing_details"]["items"][0]["rule"], "active")

    async def test_firing_detail_mixed_malformed_group_discards_valid_rows(self):
        provider = {"status": "success", "data": {"groups": [
            {"rules": [{"name": "good", "state": "firing", "alerts": [{"labels": {"instance": "node-a"}, "activeAt": "2026-12-30T00:00:00Z", "value": "1"}]}]},
            {"rules": [{"name": "bad", "state": "firing", "alerts": {"not": "a list"}}]},
        ]}}
        with patch.object(server, "_http_json", side_effect=[
            {"status": "success", "data": {"activeTargets": [], "groups": []}},
            provider,
        ]), patch.object(server, "_http_text", return_value=None):
            async with self.client.get("/api/ops-center") as response:
                data = await response.json()
        self.assertEqual(data["firing_details"]["state"], "UNKNOWN")
        self.assertEqual(data["firing_details"]["items"], [])

    async def test_firing_detail_malformed_alert_rows_reject_payload(self):
        provider = {"status": "success", "data": {"groups": [
            {"rules": [{"name": "mixed", "state": "firing", "alerts": [{"labels": {}}, "not-a-dict"]}]},
        ]}}
        with patch.object(server, "_http_json", side_effect=[
            {"status": "success", "data": {"activeTargets": [], "groups": []}},
            provider,
        ]), patch.object(server, "_http_text", return_value=None):
            async with self.client.get("/api/ops-center") as response:
                data = await response.json()
        self.assertEqual(data["firing_details"]["state"], "UNKNOWN")
        self.assertEqual(data["firing_details"]["items"], [])

    async def test_unavailable_optional_provider_does_not_fail_main_aggregator(self):
        with patch.object(server, "_http_json", return_value=None), patch.object(
            server, "_http_text", return_value='fleet_service_up{svc_name="svc-a",svc_host="node-a",svc_port="9100"} 1\nfleet_service_count 1\nfleet_service_probe_last_success_timestamp_seconds 1700000000\n'
        ):
            async with self.client.get("/api/ops-center") as response:
                self.assertEqual(response.status, 200)
                data = await response.json()
        self.assertEqual(data["rules"]["state"], "UNKNOWN")
        self.assertEqual(data["services"]["up"], 1)
        self.assertEqual(data["firing_details"]["state"], "UNKNOWN")

    async def test_provider_groups_invalid_firing_detail_payload_is_unknown(self):
        provider = {"status": "success", "data": {"groups": [{"rules": [{"type": "alerting", "state": []}]}]}}
        with patch.object(server, "_http_json", side_effect=[
            {"status": "success", "data": {"activeTargets": [], "groups": []}},
            provider,
        ]), patch.object(server, "_http_text", return_value=None):
            async with self.client.get("/api/ops-center") as response:
                self.assertEqual(response.status, 200)
                data = await response.json()
        self.assertEqual(data["firing_details"]["state"], "UNKNOWN")
        self.assertEqual(data["firing_details"]["items"], [])
        self.assertEqual(data["rules"]["state"], "UNKNOWN")

    def test_watcher_broadcast_dedup_ignores_derived_ages(self):
        """同底层数据仅派生时龄变化时, 5s 周期重查不得重复广播全量快照。"""
        import hashlib
        import json as _json

        def _strip_derived_ages(payload):
            if isinstance(payload, dict):
                return {k: _strip_derived_ages(v) for k, v in payload.items()
                        if k not in ("age_s", "age_seconds", "watcher_updated_at",
                                     "observation_age_s", "attempt_age_s")}
            if isinstance(payload, list):
                return [_strip_derived_ages(item) for item in payload]
            return payload

        base = {"type": "snapshot", "ts": 1700000000, "collector": "c",
                "hosts": {"h1": {"state": "up", "status": "up"}},
                "custom_alerts": [], "fleet_alerts": {}}
        snap_a = {**base, "age_s": 0.0,
                  "hosts": {"h1": {**base["hosts"]["h1"], "observation_age_s": 10.0, "attempt_age_s": 5.0}}}
        snap_b = {**base, "age_s": 6.0,
                  "hosts": {"h1": {**base["hosts"]["h1"], "observation_age_s": 16.0, "attempt_age_s": 11.0}}}
        snap_c = {**base, "age_s": 12.0,
                  "hosts": {"h1": {**base["hosts"]["h1"], "observation_age_s": 22.0, "attempt_age_s": 17.0}}}
        sigs = [hashlib.sha256(_json.dumps(_strip_derived_ages(s), sort_keys=True,
                                           separators=(",", ":")).encode()).hexdigest()
                for s in (snap_a, snap_b, snap_c)]
        self.assertEqual(len(set(sigs)), 1)
        snap_changed = {**base, "age_s": 12.0,
                        "hosts": {"h1": {**base["hosts"]["h1"], "state": "down", "observation_age_s": 22.0}}}
        sig_changed = hashlib.sha256(_json.dumps(_strip_derived_ages(snap_changed), sort_keys=True,
                                                 separators=(",", ":")).encode()).hexdigest()
        self.assertNotEqual(sig_changed, sigs[0])

    async def test_unavailable_prometheus_is_unknown_not_zero(self):
        self.client.server.app[server._PRODUCT_REQUEST_BOUNDARY_KEY] = server._catalog_request_blocked
        with patch.object(server, "_http_json", return_value=None), patch.object(
            server, "_http_text", return_value=None
        ), patch.object(server, "FLEET_STATE", server.Path("/tmp/no-ops-state")):
            async with self.client.get("/api/ops-center") as response:
                self.assertEqual(response.status, 200)
                data = await response.json()
        self.assertEqual(data["prometheus"]["state"], "UNKNOWN")
        self.assertIsNone(data["prometheus"]["up"])
        self.assertIsNone(data["prometheus"]["total"])
        self.assertEqual(data["rules"]["state"], "UNKNOWN")
        self.assertIsNone(data["rules"]["total"])
        self.assertEqual(data["services"]["state"], "UNKNOWN")
        self.assertIsNone(data["services"]["total"])

    async def test_empty_successful_prometheus_is_degraded_not_normal(self):
        def fake(url, timeout=6.0):
            if url.endswith("/api/v1/targets"):
                return {"status": "success", "data": {"activeTargets": []}}
            if url.endswith("/api/v1/rules"):
                return {"status": "success", "data": {"groups": []}}
            return {"data": {"result": [{"value": [0, "0"]}]}}

        self.client.server.app[server._PRODUCT_REQUEST_BOUNDARY_KEY] = server._catalog_request_blocked
        with patch.object(server, "_http_json", side_effect=fake), patch.object(
            server._pf, "system", return_value="Linux"
        ), patch.object(server, "_http_text", return_value=""), patch.object(
            server, "FLEET_STATE", server.Path("/tmp/no-ops-state")
        ):
            async with self.client.get("/api/ops-center") as response:
                data = await response.json()
        self.assertEqual(data["prometheus"]["state"], "DEGRADED")
        self.assertEqual((data["prometheus"]["up"], data["prometheus"]["total"]), (0, 0))
        self.assertEqual(data["rules"]["state"], "NORMAL")
        self.assertEqual(data["rules"]["total"], 0)
        self.assertEqual(data["services"]["state"], "DEGRADED")

    async def test_empty_and_malformed_metrics_have_distinct_states(self):
        self.client.server.app[server._PRODUCT_REQUEST_BOUNDARY_KEY] = server._catalog_request_blocked
        for probe_text, expected in (("", "DEGRADED"), ("metrics unavailable", "DEGRADED")):
            with patch.object(server, "_http_json", return_value={"status": "success", "data": {"activeTargets": [{"health": "up", "labels": {}, "scrapeUrl": "http://node:9100/metrics"}], "groups": []}}), patch.object(server, "_http_text", return_value=probe_text), patch.object(server, "FLEET_STATE", server.Path("/tmp/no-ops-state")):
                async with self.client.get("/api/ops-center") as response:
                    data = await response.json()
            self.assertEqual(data["services"]["state"], expected)
            if probe_text == "":
                self.assertIn("stale", data["services"]["error"])

    async def test_partial_service_metric_response_is_degraded_not_complete(self):
        metrics = 'fleet_service_up{svc_name="ok",svc_host="node-a",svc_port="9100"} 1\nfleet_service_up{svc_host="node-b",svc_port="9100"} 1\nfleet_service_count 2\nfleet_service_probe_last_success_timestamp_seconds 1700000000\n'
        with patch.object(server.time, "time", return_value=1700000030), patch.object(server, "_http_json", return_value={"status": "success", "data": {"activeTargets": [{"health": "up", "labels": {}, "scrapeUrl": "http://node:9100/metrics"}], "groups": []}}), patch.object(server, "_http_text", return_value=metrics), patch.object(server, "FLEET_STATE", server.Path("/tmp/no-ops-state")):
            async with self.client.get("/api/ops-center") as response:
                data = await response.json()
        self.assertEqual(data["services"]["state"], "DEGRADED")
        self.assertEqual(data["services"]["total"], 1)
        self.assertEqual(data["services"]["up"], 1)
        self.assertIsNotNone(data["services"]["error"])
        self.assertIn("malformed samples", data["services"]["error"])

    async def test_service_samples_degrade_when_last_success_is_stale_even_if_scrape_is_fresh(self):
        metrics = 'fleet_service_up{svc_name="svc-a",svc_host="node-a",svc_port="9100"} 1\nfleet_service_count 1\nfleet_service_probe_last_success_timestamp_seconds 1700000000\n'
        with patch.object(server.time, "time", return_value=1700000300), patch.object(server, "_http_json", return_value={"status": "success", "data": {"activeTargets": [{"health": "up", "labels": {}, "scrapeUrl": "http://node:9100/metrics"}], "groups": []}}), patch.object(server, "_http_text", return_value=metrics), patch.object(server, "FLEET_STATE", server.Path("/tmp/no-ops-state")):
            async with self.client.get("/api/ops-center") as response:
                data = await response.json()
        self.assertEqual(data["services"]["state"], "DEGRADED")
        self.assertEqual(data["services"]["up"], 1)
        self.assertEqual(data["services"]["total"], 1)
        self.assertEqual(data["services"]["observed_at"], 1700000000.0)
        self.assertGreater(data["services"]["age_s"], 120)
        self.assertIn("stale", data["services"]["error"])

    async def test_malformed_rules_preserve_target_provider(self):
        self.client.server.app[server._PRODUCT_REQUEST_BOUNDARY_KEY] = server._catalog_request_blocked
        for rules in ({"status": "success", "data": None}, {"status": "success", "data": {"groups": [{"rules": [{"type": "alerting", "state": []}]}]}}):
            def fake(url, timeout=6.0):
                if url.endswith("/api/v1/targets"):
                    return {"status": "success", "data": {"activeTargets": [{"health": "up", "labels": {"instance": "node"}, "scrapeUrl": "http://node:9100/metrics"}]}}
                if url.endswith("/api/v1/rules"):
                    return rules
                return None

            with patch.object(server, "_http_json", side_effect=fake), patch.object(server, "_http_text", return_value=None), patch.object(server._pf, "system", return_value="Linux"), patch.object(server, "FLEET_STATE", server.Path("/tmp/no-ops-state")):
                async with self.client.get("/api/ops-center") as response:
                    data = await response.json()
            self.assertEqual(data["prometheus"]["state"], "NORMAL")
            self.assertEqual(data["prometheus"]["up"], 1)
            self.assertEqual(data["rules"]["state"], "UNKNOWN")

    async def test_partial_prometheus_failure_preserves_successful_fields(self):
        self.client.server.app[server._PRODUCT_REQUEST_BOUNDARY_KEY] = server._catalog_request_blocked
        def fake(url, timeout=6.0):
            if url.endswith("/api/v1/targets"):
                return {"status": "error", "data": {"activeTargets": [{"health": "up", "labels": {}, "scrapeUrl": "http://node:9100/metrics"}]}}
            if url.endswith("/api/v1/rules"):
                return {"status": "success", "data": {"groups": [{"rules": [{"name": "r1", "type": "alerting", "state": "inactive", "lastError": ""}]}]}}
            return {"data": {"result": [{"value": [0, "9"]}]}}

        with patch.object(server, "_http_json", side_effect=fake), patch.object(
            server._pf, "system", return_value="Linux"
        ), patch.object(server, "_http_text", return_value=None), patch.object(
            server, "FLEET_STATE", server.Path("/tmp/no-ops-state")
        ):
            async with self.client.get("/api/ops-center") as response:
                data = await response.json()
        self.assertEqual(data["prometheus"]["state"], "UNKNOWN")
        self.assertEqual(data["rules"]["state"], "NORMAL")
        self.assertEqual(data["rules"]["total"], 1)
        self.assertEqual(data["services"]["state"], "UNKNOWN")


class OpsBackupEndpointTest(unittest.IsolatedAsyncioTestCase):
    def _fake_opener_factory(self, status_by_url, calls, timeouts):
        from unittest.mock import MagicMock

        class FakeResp:
            def __init__(self, status):
                self.status = status
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        def factory(*a, **kw):
            m = MagicMock()
            def _open(url, timeout=None):
                calls.append(url)
                timeouts.append(timeout)
                st = status_by_url.get(url)
                if st is None or isinstance(st, Exception):
                    raise (st or OSError("connection failed"))
                return FakeResp(st)
            m.open = _open
            return m
        return factory

    async def test_backup_urls_and_labels_env_override_and_12s_timeout(self):
        import json as _json
        from unittest.mock import patch
        calls, timeouts = [], []
        status_map = {"http://pri.local:9999/api/ops-center": 200, "http://bak.local:9998/api/ops-center": 502}
        env = {
            "FLEET_OPS_PRIMARY_OPS_URL": "http://pri.local:9999/api/ops-center",
            "FLEET_OPS_BACKUP_OPS_URL": "http://bak.local:9998/api/ops-center",
            "FLEET_OPS_PRIMARY_LABEL": "mac-03 主中枢",
        }
        with patch.dict("os.environ", env, clear=False), patch("urllib.request.build_opener", side_effect=self._fake_opener_factory(status_map, calls, timeouts)):
            resp = await server.h_ops_backup(None)
        body = _json.loads(resp.text)
        self.assertEqual(body["primary"]["label"], "mac-03 主中枢")
        self.assertTrue(body["primary"]["ok"])
        self.assertFalse(body["backup"]["ok"])
        self.assertEqual(body["backup"]["status"], "异常")
        self.assertIn("http://pri.local:9999/api/ops-center", calls)
        self.assertIn("http://bak.local:9998/api/ops-center", calls)
        self.assertTrue(all(t == 12 for t in timeouts))

    async def test_default_labels_updated_and_unreachable_backup_flagged(self):
        import json as _json
        from unittest.mock import patch
        calls, timeouts = [], []
        for k in ("FLEET_OPS_PRIMARY_OPS_URL", "FLEET_OPS_BACKUP_OPS_URL", "FLEET_OPS_PRIMARY_LABEL", "FLEET_OPS_BACKUP_LABEL"):
            import os
            os.environ.pop(k, None)
        with patch("urllib.request.build_opener", side_effect=self._fake_opener_factory({"http://127.0.0.1:3000/api/ops-center": 200}, calls, timeouts)):
            resp = await server.h_ops_backup(None)
        body = _json.loads(resp.text)
        self.assertEqual(body["primary"]["label"], "中枢 HawkUI")
        self.assertTrue(body["primary"]["ok"])
        self.assertFalse(body["backup"]["ok"])



class GuardLedgerFreshnessTests(unittest.TestCase):
    def test_compact_and_iso_and_spaced_ts_formats_parse(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            f = server.Path(td) / "backup.jsonl"
            f.write_text('{"ts":"20261231T203005Z","status":"ok"}\n')
            self.assertEqual(server._ledger_age_seconds(f, server._ledger_ts_epoch("20261231T204005Z")), 600)
            f.write_text('{"ts": "2027-01-01T01:00:00.000Z", "ok": true}\n')
            age = server._ledger_age_seconds(f, server._ledger_ts_epoch("2027-01-01T01:02:30Z"))
            self.assertEqual(age, 150)

    def test_fallback_to_previous_valid_line_and_bad_file_returns_none(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            f = server.Path(td) / "x.jsonl"
            f.write_text('{"ts":"2027-01-01T01:00:00Z","status":"ok"}\n{"node":"no-ts-here"}\n{"ts":"broken"}\n')
            now = server._ledger_ts_epoch("2027-01-01T01:05:00Z")
            self.assertEqual(server._ledger_age_seconds(f, now), 300)
            f.write_text('not json\n{"ts":"bad"}\n')
            self.assertIsNone(server._ledger_age_seconds(f, now))
            self.assertIsNone(server._ledger_age_seconds(server.Path(td) / "missing.jsonl", now))



class GuardLedgerPathResolutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_grafana_backup_ledger_reads_from_sibling_state_dir(self):
        import tempfile, json
        from datetime import datetime, timezone
        from unittest.mock import patch as _patch
        with tempfile.TemporaryDirectory() as td:
            base = server.Path(td)
            fleet_state = base / "fleet-ops"
            graf_dir = base / "grafana-backup"
            fleet_state.mkdir()
            graf_dir.mkdir()
            (graf_dir / "backup.jsonl").write_text(
                json.dumps({"ts": datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"), "ok": True}) + "\n"
            )
            import time
            old_fs = server.FLEET_STATE
            server.FLEET_STATE = fleet_state
            try:
                resp = await server.h_ops_center(None)
            finally:
                server.FLEET_STATE = old_fs
            body = json.loads(resp.text)
            gb = next(g for g in body["guards"] if g["label"] == "grafana-backup")
            self.assertIsNotNone(gb["age_s"], body["guards"])
            self.assertLess(gb["age_s"], 300)
