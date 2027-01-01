"""Unit tests for anycast_http_probe core contracts.

Locks four production invariants (2026-12-23):
- registry corruption is fail-closed (exit 2 + crit alert, never a silent pass)
- --skip-vip-probe never emits blackhole alerts (ACL-unapproved nodes)
- proxy whitelist 403 is crit (exit 1)
- protected notes never enter the self-heal stale plan
Plus node-scoped alert keys and policy/hairpin drift detection.
"""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest.mock import MagicMock, patch

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import anycast_http_probe as probe  # noqa: E402

REGISTRY_TEXT = """\
[[service]]
vip = "svc:alpha"
vip_port = 80
host = "host-a"
address = "100.1.1.1"
note = "normal"

[[service]]
vip = "svc:beta"
vip_port = 9090
host = "host-b"
address = "100.2.2.2"
note = "normal"
"""


class AnycastProbeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.notify = MagicMock()
        self.patches = []

        def _patch(name, value):
            p = patch.object(probe, name, value)
            p.start()
            self.patches.append(p)

        _patch("REGISTRY", self.root / "registry.toml")
        _patch("VIP_MAP", self.root / "vip_ip_map.json")
        _patch("DERP_MAP", self.root / "derp_map.toml")
        _patch("ACL_SNAPSHOT_DIR", self.root)
        _patch("NODE_TAG", "test-node")
        _patch("ALERT_CHECK", "anycast-http-blackhole-test-node")
        _patch("PROXY_ALERT_CHECK", "anycast-proxy-whitelist-broken-test-node")
        _patch("REGISTRY_ALERT_CHECK", "anycast-registry-broken-test-node")
        _patch("DRIFT_ALERT_CHECK", "anycast-policy-drift-test-node")
        _patch("_notify_import", lambda: self.notify)

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def _write_fixtures(self, approved=None):
        (self.root / "registry.toml").write_text(REGISTRY_TEXT, encoding="utf-8")
        services = approved if approved is not None else {
            "svc:alpha": ["tag:ops"], "svc:beta": ["tag:ops"]
        }
        snap = self.root / "tailscale-acl-applied-20261222.json"
        snap.write_text(json.dumps({"autoApprovers": {"services": services}}), encoding="utf-8")
        (self.root / "derp_map.toml").write_text(
            '[[region]]\nipv4 = "47.253.89.56"\nport = 8443\n', encoding="utf-8"
        )
        return snap

    def _run_main(self, argv):
        with patch.object(sys, "argv", ["anycast_http_probe", *argv]):
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                return probe.main()

    def test_registry_corrupt_fail_closed(self):
        # 缺失真源 -> 不可静默跳过，必须 exit 2 + crit 告警
        self.assertEqual(self._run_main([]), 2)
        self.notify.send.assert_called_once()
        host, check, severity, _ = self.notify.send.call_args.args
        self.assertEqual((host, check, severity),
                         ("fleet-anycast", "anycast-registry-broken-test-node", "crit"))

    def test_registry_bad_toml_fail_closed(self):
        (self.root / "registry.toml").write_text("[[service\nbroken = ", encoding="utf-8")
        self.assertEqual(self._run_main(["--skip-vip-probe", "--check"]), 2)

    def test_skip_vip_probe_no_blackhole_alert(self):
        self._write_fixtures()
        self.assertEqual(self._run_main(["--skip-vip-probe"]), 0)
        for call in self.notify.send.call_args_list:
            self.assertNotIn("anycast-http-blackhole", call.args[1])

    def test_proxy_403_crit(self):
        self._write_fixtures()
        forbidden = [{"target": "47.253.89.56:8443", "status": "HTTP/1.1 403 Forbidden"}]
        with patch.object(probe, "proxy_whitelist_check",
                          return_value={"proxy": "192.168.1.1:17890", "results": [], "forbidden": forbidden}):
            self.assertEqual(self._run_main(["--skip-vip-probe", "--proxy-check", "192.168.1.1:17890"]), 1)
        sends = [c.args for c in self.notify.send.call_args_list]
        self.assertIn(("fleet-anycast", "anycast-proxy-whitelist-broken-test-node", "crit"),
                      [(h, k, s) for h, k, s, _ in sends])

    def test_protected_note_words_skipped(self):
        with (patch.object(probe, "expected_services", return_value={
                  "svc:alpha": {"host": "host-a", "address": "100.2.2.2", "port": 80, "note": "隧道代理备用"},
              }),
              patch.object(probe, "local_tailnet_ip", return_value="100.1.1.1"),
              patch.object(probe, "local_advertised_services", return_value={"svc:alpha": {}})):
            plan = probe.self_heal_local(apply=False)
        self.assertEqual(plan["stale"], [])
        self.assertEqual(len(plan["skipped_protected"]), 1)

    def test_hairpin_risk_detection(self):
        advertised = {"svc:alpha": {"Web": {"x.ts.net:80": {
            "Handlers": {"/": {"Proxy": "http://100.1.1.1:8000"}}}}}}
        with (patch.object(probe, "expected_services", return_value={
                  "svc:alpha": {"host": "host-a", "address": "100.1.1.1", "port": 80, "note": "normal"},
              }),
              patch.object(probe, "local_tailnet_ip", return_value="100.1.1.1"),
              patch.object(probe, "local_advertised_services", return_value=advertised)):
            plan = probe.self_heal_local(apply=False)
        self.assertEqual(plan["hairpin_risks"],
                         [{"service": "svc:alpha", "proxy": "http://100.1.1.1:8000", "my_ip": "100.1.1.1"}])

    def test_expected_health_paths_from_registry(self):
        (self.root / "registry.toml").write_text(
            REGISTRY_TEXT + '\n[[service]]\nvip = "svc:gamma"\nvip_port = 80\nhost = "host-a"\nhealth_path = "/healthz"\n'
            + '\n[[service]]\nvip = "svc:stopped"\nexpected = "stopped"\nhealth_path = "/dead"\n',
            encoding="utf-8")
        self.assertEqual(probe.expected_health_paths(),
                         {"svc:alpha": "/", "svc:beta": "/", "svc:gamma": "/healthz"})

    def test_probe_http_passes_explicit_host_header(self):
        fake_resp = MagicMock()
        fake_resp.__enter__.return_value = MagicMock(status=200)
        fake_opener = MagicMock()
        fake_opener.open.return_value = fake_resp
        with patch.object(probe.urllib.request, "build_opener", return_value=fake_opener):
            alive, code = probe.probe_http("http://100.92.47.60:80/world.html",
                                           host_header="world-observatory.starling-lungfish.ts.net")
        self.assertTrue(alive)
        self.assertEqual(code, 200)
        req = fake_opener.open.call_args.args[0]
        self.assertEqual(req.headers.get("Host"), "world-observatory.starling-lungfish.ts.net")

    def test_probe_http_uses_timeout_override_and_default(self):
        fake_resp = MagicMock()
        fake_resp.__enter__.return_value = MagicMock(status=200)
        fake_opener = MagicMock()
        fake_opener.open.return_value = fake_resp
        with patch.object(probe.urllib.request, "build_opener", return_value=fake_opener):
            probe.probe_http("http://100.1.1.1/x", timeout=20.0)
            self.assertEqual(fake_opener.open.call_args.kwargs["timeout"], 20.0)
            probe.probe_http("http://100.1.1.1/x")
            self.assertEqual(fake_opener.open.call_args.kwargs["timeout"], probe.TIMEOUT)

    def test_expected_probe_timeouts_from_registry(self):
        fake_reg = {"service": [
            {"vip": "svc:doc-backup", "probe_timeout_s": 20},
            {"vip": "svc:fast", "probe_timeout_s": "abc"},
            {"vip": "svc:zero", "probe_timeout_s": 0},
        ]}
        with patch.object(probe, "_load_registry", return_value=fake_reg):
            self.assertEqual(probe.expected_probe_timeouts(), {"svc:doc-backup": 20.0})

    def test_policy_drift_missing_autoapprover(self):
        self._write_fixtures(approved={"svc:alpha": ["tag:ops"]})
        drift = probe.policy_drift_check({"svc:alpha": 80, "svc:beta": 9090})
        self.assertEqual(drift["missing_autoapprovers"], ["svc:beta"])

    def test_alert_keys_are_node_scoped(self):
        self.assertTrue(probe.ALERT_CHECK.startswith("anycast-http-blackhole-"))
        self.assertNotEqual(probe.ALERT_CHECK, "anycast-http-blackhole")
        self.assertTrue(probe.PROXY_ALERT_CHECK.startswith("anycast-proxy-whitelist-broken-"))
        self.assertTrue(probe.REGISTRY_ALERT_CHECK.startswith("anycast-registry-broken-"))
        self.assertTrue(probe.DRIFT_ALERT_CHECK.startswith("anycast-policy-drift-"))


if __name__ == "__main__":
    unittest.main()
