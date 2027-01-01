"""Contract tests for the first DNS and HTTPS service probes."""
import hashlib
import ssl
import subprocess
import sys
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import service_health as service

DNS = {
    "type": "dns", "name": "ops.remote.svc.unit.internal", "expected_a": "100.127.82.84",
    "zone": "remote.svc.unit.internal", "soa_serial": 2026112701,
}
HTTPS = {
    "type": "https-summary", "name": DNS["name"], "path": "/ops/summary",
    "source": "control-01", "ca_sha256": "a" * 64,
}
HEADER = ";; ->>HEADER<<- opcode: QUERY, status: NOERROR, id: 100\n;; flags: qr aa; QUERY: 1\n"
ANSWER = HEADER + f"{DNS['name']}. 60 IN A 100.127.82.84\n"
SOA = HEADER + f"{DNS['zone']}. 60 IN SOA ns.example. hostmaster.example. 2026112701 180 60 86400 60\n"


class TestServiceHealth(unittest.TestCase):
    def test_dns_probes_both_transports_and_soa(self):
        seen = []

        def run(args):
            seen.append(args)
            reply = SOA if "SOA" in args else ANSWER
            return subprocess.CompletedProcess(args, 0, reply, "")

        result = service.check_dns("100.111.221.105", 53, DNS, run=run)
        self.assertEqual({"udp": "PASS", "tcp": "PASS"}, result)
        self.assertEqual(4, len(seen))
        self.assertEqual(2, sum("+tcp" in args for args in seen))

    def test_dns_wrong_zone_revision_and_non_authoritative_are_detected(self):
        def run(args):
            reply = SOA.replace("2026112701", "2026112700") if "SOA" in args else ANSWER
            if "+tcp" in args:
                reply = reply.replace("qr aa", "qr")
            return subprocess.CompletedProcess(args, 0, reply, "")

        self.assertEqual(
            {"udp": "UNEXPECTED_ANSWER", "tcp": "NOT_AUTHORITATIVE"},
            service.check_dns("100.111.221.105", 53, DNS, run=run),
        )

    def test_https_pass_requires_fresh_business_response_and_strict_tls(self):
        seen = []

        def run(args):
            seen.append(args)
            return subprocess.CompletedProcess(args, 0, '{"source":"control-01","stale":false}', "")

        with patch.object(service, "trusted_leaf", return_value=Path("/my/trusted.pem")):
            self.assertEqual("PASS", service.check_https("100.127.82.84", 9443, HTTPS, Path("/certs"), run=run))
        self.assertIn("--cacert", seen[0])
        self.assertIn("--resolve", seen[0])
        self.assertNotIn("--insecure", seen[0])
        self.assertNotIn("-L", seen[0])

    def test_https_stale_and_unpinned_cert_are_distinguishable(self):
        result = subprocess.CompletedProcess([], 0, '{"source":"control-01","stale":true}', "")
        with patch.object(service, "trusted_leaf", return_value=Path("/my/trusted.pem")):
            self.assertEqual("STALE", service.check_https("100.127.82.84", 9443, HTTPS, Path("/certs"), run=lambda _: result))
        with patch.object(service, "trusted_leaf", return_value=None):
            self.assertEqual("TRUST_UNAVAILABLE", service.check_https("100.127.82.84", 9443, HTTPS, Path("/certs")))

    def test_tls_expiry_checks_verified_pinned_peer_at_exact_boundary(self):
        peer = b"test peer DER"
        digest = hashlib.sha256(peer).hexdigest()
        health = dict(HTTPS, ca_sha256=digest, expiry_warn_days=30)
        wire = MagicMock()
        tls = wire.__enter__.return_value
        expiry_text = "Mar 27 03:00:00 2027 GMT"
        tls.getpeercert.side_effect = lambda binary_form=False: peer if binary_form else {"notAfter": expiry_text}
        expiry = ssl.cert_time_to_seconds(expiry_text)
        with patch.object(service, "trusted_leaf_pem", create=True, return_value="pinned PEM") as pinned, \
             patch.object(service.ssl, "SSLContext") as tls_context, \
             patch.object(service.socket, "create_connection") as connect, \
             patch.object(service.time, "time", return_value=expiry - 30 * 86400) as clock:
            tls_context.return_value.wrap_socket.return_value = wire
            self.assertEqual("CERTIFICATE_EXPIRING", service.check_tls_expiry("100.127.82.84", 9443, health, Path("/certs")))
            clock.return_value -= 1
            self.assertEqual("PASS", service.check_tls_expiry("100.127.82.84", 9443, health, Path("/certs")))
            clock.return_value = expiry
            self.assertEqual("CERTIFICATE_INVALID", service.check_tls_expiry("100.127.82.84", 9443, health, Path("/certs")))
        pinned.assert_called_with(Path("/certs"), digest)
        tls_context.assert_called_with(ssl.PROTOCOL_TLS_CLIENT)
        tls_context.return_value.load_verify_locations.assert_called_with(cadata="pinned PEM")
        tls_context.return_value.wrap_socket.assert_called_with(
            connect.return_value.__enter__.return_value, server_hostname=DNS["name"],
        )
        self.assertEqual(connect.call_args.args[0], ("100.127.82.84", 9443))
        self.assertGreater(connect.call_args.kwargs["timeout"], 0)

    def test_tls_expiry_fails_closed_on_missing_trust_mismatch_and_network_errors(self):
        health = dict(HTTPS, expiry_warn_days=30)
        address, port, trust = "100.127.82.84", 9443, Path("/certs")
        with patch.object(service, "trusted_leaf_pem", create=True, return_value=None), \
             patch.object(service.socket, "create_connection") as connect:
            self.assertEqual("TRUST_UNAVAILABLE", service.check_tls_expiry(address, port, health, trust))
            connect.assert_not_called()
        with patch.object(service, "trusted_leaf_pem", create=True, return_value="pinned PEM"), \
             patch.object(service.ssl, "SSLContext") as context, \
             patch.object(service.socket, "create_connection") as connect:
            wire = context.return_value.wrap_socket.return_value.__enter__.return_value
            wire.getpeercert.return_value = b"mismatching certificate"
            self.assertEqual("CERTIFICATE_INVALID", service.check_tls_expiry(address, port, health, trust))
            wire.getpeercert.assert_called_once_with(binary_form=True)
            context.return_value.wrap_socket.side_effect = ssl.SSLCertVerificationError("wrong name")
            self.assertEqual("CERTIFICATE_INVALID", service.check_tls_expiry(address, port, health, trust))
            for failure, status in ((TimeoutError(), "TIMEOUT"), (ConnectionRefusedError(), "REQUEST_FAILED")):
                with self.subTest(status=status):
                    connect.side_effect = failure
                    self.assertEqual(status, service.check_tls_expiry(address, port, health, trust))

    def test_observe_emits_expiry_only_when_registered_and_keeps_https_result(self):
        hosts = [{"id": "infra-net-01", "tailnet_ip": "100.127.82.84"}]
        endpoints = [
            {"id": "legacy", "host": "infra-net-01", "port": 9443, "health": HTTPS},
            {"id": "with-expiry", "host": "infra-net-01", "port": 9444, "health": dict(HTTPS, expiry_warn_days=30)},
            {"id": "dns", "host": "infra-net-01", "port": 53, "health": DNS},
        ]
        with patch.object(service, "check_system_address", return_value="PASS") as resolver, \
             patch.object(service, "check_https", return_value="PASS"), \
             patch.object(service, "check_dns", return_value={"udp": "PASS", "tcp": "PASS"}), \
             patch.object(service, "check_tls_expiry", create=True, return_value="CERTIFICATE_EXPIRING") as expiry:
            rows = service.observe(hosts, endpoints, Path("/certs"))["endpoints"]
        self.assertEqual(rows["legacy"]["checks"], {"address": "PASS", "https": "PASS"})
        self.assertEqual(rows["dns"]["checks"], {"address": "PASS", "udp": "PASS", "tcp": "PASS"})
        self.assertEqual(
            rows["with-expiry"]["checks"],
            {"address": "PASS", "https": "PASS", "tls_expiry": "CERTIFICATE_EXPIRING"},
        )
        self.assertEqual(rows["with-expiry"]["status"], "DEGRADED")
        expiry.assert_called_once_with("100.127.82.84", 9444, endpoints[1]["health"], Path("/certs"))
        self.assertEqual(resolver.call_count, 2)


    def test_address_recovery_keeps_transport_failure_degraded(self):
        hosts = [{"id": "infra-net-01", "tailnet_ip": None}]
        endpoints = [{"id": "dns", "host": "infra-net-01", "port": 53, "health": DNS}]
        transport_result = {"udp": "PASS", "tcp": "TIMEOUT"}
        with patch.object(service, "check_dns", return_value=transport_result) as dns:
            missing = service.observe(hosts, endpoints, Path("/certs"))["endpoints"]["dns"]
            self.assertEqual(missing["checks"], {"address": "UNAVAILABLE"})
            self.assertEqual(missing["status"], "DEGRADED")
            dns.assert_not_called()

            hosts[0]["tailnet_ip"] = "100.127.82.84"
            present = service.observe(hosts, endpoints, Path("/certs"))["endpoints"]["dns"]
            self.assertEqual(present["checks"], {"address": "PASS", **transport_result})
            self.assertEqual(present["status"], "DEGRADED")
            dns.assert_called_once_with("100.127.82.84", 53, DNS)

    def test_system_address_requires_exact_ipv4_answer_set(self):
        expected_ip = "100.127.82.84"
        cases = (
            (0, f"{expected_ip}\n{expected_ip}\n", "PASS"),
            (0, "100.64.0.5\n", "UNEXPECTED_ANSWER"),
            (0, f"{expected_ip}\n100.64.0.5\n", "UNEXPECTED_ANSWER"),
            (0, "", "UNAVAILABLE"),
            (1, "", "UNAVAILABLE"),
        )
        for exit_code, output, expected in cases:
            with self.subTest(exit_code=exit_code, output=output):
                run = MagicMock(return_value=subprocess.CompletedProcess([], exit_code, output))
                self.assertEqual(service.check_system_address(expected_ip, HTTPS["name"], run=run), expected)
                args = run.call_args.args[0]
                self.assertEqual(args[:3], [sys.executable, "-I", "-c"])
                self.assertEqual(args[-1], HTTPS["name"] + ".")

    def test_system_address_distinguishes_lookup_timeout_and_missing_probe(self):
        for error, expected in (
            (subprocess.TimeoutExpired("getaddrinfo", 8), "TIMEOUT"),
            (OSError("resolver process unavailable"), "PROBE_UNAVAILABLE"),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(
                    service.check_system_address("100.127.82.84", HTTPS["name"], run=MagicMock(side_effect=error)),
                    expected,
                )

    def test_observe_runs_pinned_https_and_expiry_even_when_system_lookup_fails(self):
        host = {"id": "infra-net-01", "tailnet_ip": "100.127.82.84"}
        health = dict(HTTPS, expiry_warn_days=30)
        endpoint = {"id": "summary", "host": host["id"], "port": 9443, "health": health}
        trust_dir = Path("/certs")
        with (
            patch.object(service, "check_system_address", return_value="UNAVAILABLE") as resolver,
            patch.object(service, "check_https", return_value="PASS") as https,
            patch.object(service, "check_tls_expiry", return_value="PASS") as expiry,
        ):
            observed = service.observe([host], [endpoint], trust_dir)["endpoints"]["summary"]
            self.assertEqual(observed["status"], "DEGRADED")
            self.assertEqual(observed["checks"], {"address": "UNAVAILABLE", "https": "PASS", "tls_expiry": "PASS"})
            resolver.assert_called_once_with(host["tailnet_ip"], health["name"])
            https.assert_called_once_with(host["tailnet_ip"], endpoint["port"], health, trust_dir)
            expiry.assert_called_once_with(host["tailnet_ip"], endpoint["port"], health, trust_dir)

            for probe in (resolver, https, expiry):
                probe.reset_mock()
            host["tailnet_ip"] = None
            missing = service.observe([host], [endpoint], trust_dir)["endpoints"]["summary"]
            self.assertEqual(missing["status"], "DEGRADED")
            self.assertEqual(missing["checks"], {"address": "UNAVAILABLE"})
            for probe in (resolver, https, expiry):
                probe.assert_not_called()

    def test_gateway_diagnostics_distinguish_liveness_and_readiness(self):
        health = dict(HTTPS, gateway={
            "liveness_path": "/healthz", "readiness_path": "/readyz", "node": "unit-node-02",
        })
        live = '{"role":"network","service":"nginx","node":"unit-node-02","status":"up"}'
        ready = '{"source":"control-01","status":"up","age_seconds":900}'
        cases = (
            (live, 200, ready, 200, "PASS", "PASS"),
            (live, 200, ready, 503, "PASS", "REQUEST_FAILED"),
            (live, 301, ready, 200, "REQUEST_FAILED", "PASS"),
            (live.replace("unit-node-02", "other-node"), 200, ready, 200, "UNEXPECTED_SOURCE", "PASS"),
            (live.replace("nginx", "other"), 200, ready, 200, "UNEXPECTED_SOURCE", "PASS"),
            (live.replace('"status":"up"', '"status":"down"'), 200, ready, 200, "UNAVAILABLE", "PASS"),
            (live, 200, ready.replace("control-01", "other-source"), 200, "PASS", "UNEXPECTED_SOURCE"),
            (live, 200, ready.replace("900", "901"), 200, "PASS", "STALE"),
            (live, 200, ready.replace("900", "-1"), 200, "PASS", "INVALID_RESPONSE"),
            (live, 200, ready.replace("900", "true"), 200, "PASS", "INVALID_RESPONSE"),
            (live, 200, ready.replace("900", "NaN"), 200, "PASS", "INVALID_RESPONSE"),
            (live, 200, ready.replace("900", "1e999"), 200, "PASS", "INVALID_RESPONSE"),
            (live, 200, "invalid json", 200, "PASS", "INVALID_RESPONSE"),
        )
        for liveness, live_code, readiness, ready_code, expected_live, expected_ready in cases:
            with self.subTest(live_code=live_code, ready_code=ready_code,
                              liveness=liveness, readiness=readiness):
                responses = {"/healthz": (liveness, live_code), "/readyz": (readiness, ready_code)}
                seen = []

                def run(args):
                    seen.append(args)
                    path = args[-1].split(":9443", 1)[1]
                    body, status = responses[path]
                    return subprocess.CompletedProcess(args, 0, f"{body}\n{status}", "")

                with patch.object(service, "trusted_leaf", return_value=Path("/my/trusted.pem")):
                    diagnostics = service.check_gateway("100.127.82.84", 9443, health, Path("/certs"), run=run)
                self.assertEqual(diagnostics, {"liveness": expected_live, "readiness": expected_ready})
                self.assertEqual(len(seen), 2)
                for args in seen:
                    self.assertIn("--cacert", args)
                    self.assertIn("--resolve", args)
                    self.assertIn("--write-out", args)
                    self.assertNotIn("--insecure", args)
                    self.assertNotIn("--location", args)
                    self.assertNotIn("-L", args)

    def test_gateway_diagnostic_faults_aggregate_on_the_existing_https_key(self):
        host = {"id": "infra-net-01", "tailnet_ip": "100.127.82.84"}
        health = dict(HTTPS, expiry_warn_days=30, gateway={
            "liveness_path": "/healthz", "readiness_path": "/readyz", "node": "unit-node-02",
        })
        endpoint = {"id": "summary", "host": host["id"], "port": 9443, "health": health}
        trust_dir = Path("/certs")
        for summary, live, ready, result in (
            ("PASS", "PASS", "PASS", "PASS"),
            ("PASS", "PASS", "REQUEST_FAILED", "REQUEST_FAILED"),
            ("PASS", "UNAVAILABLE", "REQUEST_FAILED", "UNAVAILABLE"),
            ("STALE", "UNAVAILABLE", "REQUEST_FAILED", "STALE"),
        ):
            with (
                self.subTest(summary=summary, liveness=live, readiness=ready),
                patch.object(service, "check_system_address", return_value="PASS"),
                patch.object(service, "check_https", return_value=summary),
                patch.object(service, "check_tls_expiry", return_value="PASS"),
                patch.object(service, "check_gateway", create=True, return_value={
                    "liveness": live, "readiness": ready,
                }) as gateway,
            ):
                observed = service.observe([host], [endpoint], trust_dir)["endpoints"]["summary"]
                self.assertEqual(observed["checks"], {"address": "PASS", "https": result, "tls_expiry": "PASS"})
                self.assertEqual(observed["gateway_checks"], {"liveness": live, "readiness": ready})
                self.assertEqual(observed["status"], "PASS" if result == "PASS" else "DEGRADED")
                gateway.assert_called_once_with(host["tailnet_ip"], endpoint["port"], health, trust_dir)


if __name__ == "__main__":
    unittest.main()
