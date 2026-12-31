"""Offline contract tests for HawkUI's read-only service-health bridge."""

import asyncio
import json
import ssl
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from hawkui import server


ENDPOINT_ID = "infra-net-01-coredns"


def fresh_summary():
    return {"service_health": {
        "state": "FRESH",
        "observed_at": int(time.time()),
        "endpoints": {
            ENDPOINT_ID: {"status": "PASS", "checks": {"tcp": "PASS", "udp": "PASS"}},
        },
    }}


class ServiceCoverageProjectionTest(unittest.TestCase):
    NOW = 1_800_000_000
    ACTIVE = ["fixture-a", "fixture-b"]
    PASS = {"status": "PASS", "checks": {"tcp": "PASS"}}
    FAILED = {"status": "DEGRADED", "checks": {"tcp": "TIMEOUT"}}

    def project(self, endpoints, lifecycle=None, age=0):
        from hawkui.service_health import project_service_health
        reading = {"state": "FRESH", "observed_at": self.NOW - age, "endpoints": endpoints}
        if lifecycle is not None:
            reading["lifecycle"] = lifecycle
        return project_service_health({"service_health": reading}, self.NOW)

    def test_coverage_complete_partial_and_observed_failure(self):
        lifecycle = {"active": self.ACTIVE, "retired": []}
        for endpoints, state, missing in [
            ({"fixture-a": self.PASS, "fixture-b": self.PASS}, "COMPLETE", 0),
            ({"fixture-a": self.PASS}, "PARTIAL", 1),
            ({}, "PARTIAL", 2),
            ({"fixture-a": self.PASS, "fixture-b": self.FAILED}, "COMPLETE", 0),
        ]:
            with self.subTest(state=state, endpoints=endpoints):
                reading = self.project(endpoints, lifecycle)
                self.assertEqual(reading["state"], "FRESH")
                self.assertEqual(reading["endpoints"], endpoints)
                coverage = reading["coverage"]
                self.assertEqual(coverage["state"], state)
                self.assertEqual(coverage["expected_active"], 2)
                self.assertEqual(coverage["observed_unique"], len(endpoints))
                self.assertEqual(coverage["missing_count"], missing)
                self.assertEqual(coverage["provenance"], "inventory_lifecycle")

    def test_unknown_and_invalid_lifecycle_do_not_claim_denominator(self):
        rows = {"fixture-a": self.PASS}
        for lifecycle, state in [
            (None, "UNKNOWN"),
            ({"active": ["fixture-a", "fixture-a"], "retired": []}, "INVALID"),
            ({"active": ["fixture-a"], "retired": ["fixture-a"]}, "INVALID"),
            ({"active": [], "retired": []}, "INVALID"),
            ({"active": ["fixture-a"], "retired": "invalid"}, "INVALID"),
        ]:
            with self.subTest(lifecycle=lifecycle):
                reading = self.project(rows, lifecycle)
                self.assertEqual(reading["state"], "FRESH")
                self.assertEqual(reading["coverage"]["state"], state)
                self.assertIsNone(reading["coverage"]["expected_active"])
                self.assertEqual(reading["coverage"]["observed_unique"], 1)

    def test_unregistered_rows_do_not_count_as_expected(self):
        reading = self.project({"fixture-a": self.PASS, "fixture-c": self.PASS},
                               {"active": self.ACTIVE, "retired": []})
        coverage = reading["coverage"]
        self.assertEqual(coverage["state"], "INVALID")
        self.assertEqual(coverage["missing_count"], 1)
        self.assertEqual(coverage["unexpected_count"], 1)
        self.assertEqual(coverage["observed_unique"], 2)

    def test_retired_only_and_stale(self):
        lifecycle = {"active": [], "retired": self.ACTIVE}
        reading = self.project({}, lifecycle)
        self.assertEqual(reading["coverage"]["state"], "COMPLETE")
        self.assertEqual(reading["coverage"]["expected_active"], 0)
        self.assertEqual(reading["coverage"]["retired_count"], 2)
        malformed = self.project({}, {"active": [], "retired": []})
        self.assertEqual(malformed["coverage"]["state"], "INVALID")
        reading = self.project({}, lifecycle, age=700)
        self.assertEqual(reading["state"], "STALE")
        self.assertNotIn("coverage", reading)

    def test_inventory_lifecycle_producer_to_receiver_and_fallback_contract(self):
        # Use the production lifecycle helper on synthetic declarations. No
        # observer, probe, SSH or network is invoked.
        from tools.service_health import endpoint_lifecycle
        from hawkui.service_health import project_m6_probes
        declarations = [
            {"id": "fixture-a", "health": {"type": "dns"}},
            {"id": "fixture-b", "health": {"type": "dns"}},
            {"id": "fixture-old", "status": "retired", "health": {"type": "dns"}},
            {"id": "fixture-planned", "status": "planned", "health": {"type": "dns"}},
        ]
        lifecycle = endpoint_lifecycle(declarations)
        rows = {"fixture-a": {**self.PASS, "observed_at": self.NOW}}
        snapshot = {"schema": 1, "observer": "mini-home-01", "observed_at": self.NOW,
                    "endpoints": rows, "lifecycle": lifecycle}
        result = project_m6_probes(snapshot, self.NOW)
        self.assertEqual(result["coverage"]["state"], "PARTIAL")
        self.assertEqual(result["coverage"]["expected_active"], 2)
        self.assertEqual(result["coverage"]["retired_count"], 1)
        snapshot.pop("lifecycle")
        self.assertEqual(project_m6_probes(snapshot, self.NOW)["coverage"]["state"], "UNKNOWN")

    def test_duplicate_endpoint_json_rejected(self):
        from hawkui.service_health import decode_json
        with self.assertRaises(ValueError):
            decode_json(b'{"endpoints":{"fixture-a":{},"fixture-a":{}}}')


class ServiceHealthAPITest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.config_path = root / "config.json"
        self.state_dir = root / "state"
        self.state_dir.mkdir()
        self.cert_path = root / "upstream.pem"
        self.key_path = root / "upstream.key"
        for filename in ("state.json", "history.jsonl", "alerts.json"):
            (self.state_dir / filename).write_bytes(b"fixture\n")
        for attribute in ("CONFIG_PATH", "CONFIG", "FLEET_STATE", "_cache", "_topo_cache"):
            original = getattr(server, attribute)
            self.addCleanup(setattr, server, attribute, original.copy() if isinstance(original, dict) else original)
        self.original_http_status = server._http_status
        self.addCleanup(setattr, server, "_http_status", self.original_http_status)
        self.original_launchd_probe = server._pf.system
        server._pf.system = lambda: "Linux"
        self.addCleanup(setattr, server._pf, "system", self.original_launchd_probe)

    async def start_client(self, config=None):
        if config is not None:
            self.config_path.write_text(json.dumps({"service_health": config}))
        client = TestClient(TestServer(server.make_app(config_path=self.config_path, state_path=self.state_dir)))
        self.addAsyncCleanup(client.close)
        await client.start_server()
        return client

    async def get_projection(self, client, **kwargs):
        async with client.get("/api/service-health", **kwargs) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get("Cache-Control"), "no-store")
            return await response.json()

    async def test_missing_config_is_disabled_and_never_reads_state(self):
        client = await self.start_client()
        self.assertEqual(await self.get_projection(client), {"state": "DISABLED"})
        self.assertEqual(json.loads(self.config_path.read_text())["service_health"], {"cert_path": ""})
        for filename in ("state.json", "history.jsonl", "alerts.json"):
            self.assertEqual((self.state_dir / filename).read_bytes(), b"fixture\n")

    async def test_untrusted_host_is_rejected(self):
        client = await self.start_client()
        for host in ("dashboard.example", "127.0.0.1.dashboard.example", "localhost:abc"):
            with self.subTest(host=host):
                async with client.get("/api/service-health", headers={"Host": host}) as response:
                    self.assertEqual(response.status, 403)
        self.assertEqual(
            await self.get_projection(client, headers={"Host": "localhost:3010"}),
            {"state": "DISABLED"},
        )

    async def test_missing_or_invalid_certificate_is_unavailable(self):
        client = await self.start_client({"cert_path": str(self.cert_path)})
        self.assertEqual(await self.get_projection(client), {"state": "UNAVAILABLE"})
        self.cert_path.write_text("not a certificate")
        self.assertEqual(await self.get_projection(client), {"state": "UNAVAILABLE"})

    def make_certificates(self, cert_path, key_path):
        subprocess.run(
            [
                "/usr/bin/openssl", "req", "-new", "-x509", "-newkey", "rsa:2048", "-nodes",
                "-days", "1", "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                "-out", str(cert_path), "-keyout", str(key_path),
            ],
            check=True,
            capture_output=True,
            timeout=10,
        )
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert_path, key_path)
        return context

    async def start_upstream(self, handler, redirected=None):
        from hawkui import service_health

        context = await asyncio.to_thread(self.make_certificates, self.cert_path, self.key_path)
        upstream = web.Application()
        upstream.router.add_get("/ops/summary", handler)
        if redirected is not None:
            upstream.router.add_get("/other", redirected)
        instance = TestServer(upstream, scheme="https")
        self.addAsyncCleanup(instance.close)
        await instance.start_server(ssl=context)
        patcher = patch.object(service_health, "SUMMARY_URL", str(instance.make_url("/ops/summary")))
        patcher.start()
        self.addCleanup(patcher.stop)
        return service_health

    async def test_fresh_stale_and_invalid_projections_are_redacted(self):
        observed = int(time.time()) - 5
        endpoint = {
            "status": "DEGRADED",
            "checks": {"tcp": "PASS", "udp": "NOT_AUTHORITATIVE"},
            "host": "private.example",
            "address": "192.0.2.1",
            "observed_at": observed,
        }
        upstream = {
            "source": "private.example",
            "hosts": 20,
            "maintenance": {"details": "private.example"},
            "service_health": {
                "state": "FRESH",
                "observed_at": observed,
                "age_seconds": 900,
                "observer": "private.example",
                "endpoints": {ENDPOINT_ID: endpoint},
            },
        }

        async def summary(request):
            return web.json_response(upstream)

        await self.start_upstream(summary)
        client = await self.start_client({"cert_path": str(self.cert_path)})
        reading = await self.get_projection(client)
        self.assertEqual(reading, {
            "state": "FRESH", "observed_at": observed, "age_seconds": reading["age_seconds"],
            "ttl_seconds": 660,
            "coverage": {"state": "UNKNOWN", "provenance": "unavailable", "expected_active": None,
                         "observed_unique": 1, "missing_count": None, "unexpected_count": None,
                         "retired_count": None},
            "endpoints": {
                ENDPOINT_ID: {"status": "DEGRADED", "checks": {"tcp": "PASS", "udp": "NOT_AUTHORITATIVE"}},
            },
        })
        self.assertGreaterEqual(reading["age_seconds"], 5)
        self.assertLess(reading["age_seconds"], 15)
        upstream["service_health"]["observed_at"] = observed - 660
        reading = await self.get_projection(client)
        self.assertEqual(reading, {
            "state": "STALE", "observed_at": observed - 660, "age_seconds": reading["age_seconds"],
        })
        self.assertGreater(reading["age_seconds"], 660)

        upstream["service_health"]["observed_at"] = observed
        upstream["service_health"]["state"] = "STALE"
        self.assertEqual((await self.get_projection(client))["state"], "STALE")

        upstream["service_health"]["state"] = "FRESH"
        endpoint["checks"]["udp"] = "private.example"
        self.assertEqual(await self.get_projection(client), {"state": "UNAVAILABLE"})
        upstream.pop("service_health")
        self.assertEqual(await self.get_projection(client), {"state": "UNAVAILABLE"})
        for filename in ("state.json", "history.jsonl", "alerts.json"):
            self.assertEqual((self.state_dir / filename).read_bytes(), b"fixture\n")

    async def test_refuses_redirects(self):
        async def summary(request):
            return web.Response(status=302, headers={"Location": "/other"})

        async def redirected(request):
            return web.json_response(fresh_summary())

        await self.start_upstream(summary, redirected=redirected)
        client = await self.start_client({"cert_path": str(self.cert_path)})
        self.assertEqual(await self.get_projection(client), {"state": "UNAVAILABLE"})

    async def test_requires_configured_tls_trust_and_the_correct_name(self):
        async def summary(request):
            return web.json_response(fresh_summary())

        service_health = await self.start_upstream(summary)
        other_cert_path = self.cert_path.with_name("other.pem")
        other_key_path = self.key_path.with_name("other.key")
        await asyncio.to_thread(self.make_certificates, other_cert_path, other_key_path)
        client = await self.start_client({"cert_path": str(self.cert_path)})
        self.assertEqual((await self.get_projection(client))["state"], "FRESH")

        loop = asyncio.get_running_loop()
        loop.set_debug(False)  # The expected TLS handshake rejection resets the server-side socket.
        self.addCleanup(loop.set_debug, True)
        with patch.object(service_health, "SUMMARY_URL", service_health.SUMMARY_URL.replace("127.0.0.1", "localhost")):
            self.assertEqual(await self.get_projection(client), {"state": "UNAVAILABLE"})
        with patch.dict(server.CONFIG, {"service_health": {"cert_path": str(other_cert_path)}}):
            with patch.dict("os.environ", {"SSL_CERT_FILE": str(self.cert_path)}):
                self.assertEqual(await self.get_projection(client), {"state": "UNAVAILABLE"})

    async def test_rejects_invalid_and_oversized_response_bodies(self):
        async def summary(request):
            if send_large_body:
                response = web.StreamResponse()
                await response.prepare(request)
                payload = json.dumps({**fresh_summary(), "extra": "x" * 14000}).encode()
                await response.write(payload[:8192])
                await response.write(payload[8192:])
                return response
            return web.Response(body=b"{invalid json")

        send_large_body = False
        service_health = await self.start_upstream(summary)
        client = await self.start_client({"cert_path": str(self.cert_path)})
        self.assertEqual(await self.get_projection(client), {"state": "UNAVAILABLE"})
        send_large_body = True
        self.assertEqual((await self.get_projection(client))["state"], "FRESH")
        with patch.object(service_health, "MAX_RESPONSE_BYTES", 8192):
            self.assertEqual(await self.get_projection(client), {"state": "UNAVAILABLE"})

    async def test_transport_timeout_is_reported_as_unavailable(self):
        release = asyncio.Event()

        async def summary(request):
            await release.wait()
            return web.json_response(fresh_summary())

        service_health = await self.start_upstream(summary)
        client = await self.start_client({"cert_path": str(self.cert_path)})
        try:
            with (
                patch.object(service_health, "REQUEST_TIMEOUT_SECONDS", 0.2),
                patch.object(service_health, "fetch_ssh_json", return_value=None),
            ):
                self.assertEqual(await asyncio.wait_for(self.get_projection(client), 2), {"state": "UNAVAILABLE"})
        finally:
            release.set()


if __name__ == "__main__":
    unittest.main()
