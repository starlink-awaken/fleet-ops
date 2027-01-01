import sys
import json
import stat
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import service_health_monitor as monitor


class ServiceHealthMonitorTests(unittest.TestCase):
    def setUp(self):
        self.emit = Mock()
        self.resolve = Mock(return_value=False)
        self.endpoints = [
            {"id": "dns-a", "host": "infra-net-01", "status": "active", "health": {"type": "dns"}},
            {"id": "https-a", "host": "infra-net-01", "status": "active", "health": {"type": "https-summary", "expiry_warn_days": 30}},
            {"id": "dns-old", "host": "infra-net-01", "status": "retired", "health": {"type": "dns"}},
        ]

    def reconcile(self, rows):
        return monitor.reconcile({"endpoints": rows}, self.endpoints, now=123,
                                 emit=self.emit, resolve=self.resolve)

    def test_cycle_uses_the_existing_m4_service_health_trust_directory(self):
        cycle = (Path(__file__).resolve().parents[1] / "tools" / "cycle.sh").read_text()
        invocation = (
            '  step service_health /opt/homebrew/bin/python3.13 -I -B tools/service_health_monitor.py \\\n'
            '    --trust-dir "$STATE/service-health-trust" --output "$STATE/service-health/service-health.json" || \\\n'
        )
        self.assertIn(invocation, cycle)
        self.assertNotIn("$CONF/service-trust", cycle)

    def test_monitor_cli_imports_in_isolated_python_mode(self):
        script = Path(__file__).resolve().parents[1] / "tools" / "service_health_monitor.py"
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(script), "--help"],
            capture_output=True, text=True, timeout=10, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("usage:", result.stdout.lower())

    def test_failed_checks_open_only_the_observed_check_incidents(self):
        report = self.reconcile({
            "dns-a": {"checks": {"address": "PASS", "udp": "TIMEOUT", "tcp": "PASS"}},
            "https-a": {"checks": {"address": "PASS", "https": "STALE", "tls_expiry": "PASS"}},
        })
        self.assertEqual(report["opened_or_refreshed"], 2)
        self.assertEqual(self.emit.call_args_list[0].args[:3], ("infra-net-01", "svc:dns-a:udp", "warn"))
        self.assertEqual(self.emit.call_args_list[1].args[:3], ("infra-net-01", "svc:https-a:https", "warn"))
        self.assertEqual(self.resolve.call_count, 7)

    def test_missing_checks_remain_unknown_and_do_not_resolve(self):
        report = self.reconcile({"dns-a": {"checks": {"address": "UNAVAILABLE"}}})
        self.assertEqual(report["opened_or_refreshed"], 1)
        self.assertEqual(self.resolve.call_count, 3)
        self.assertEqual(report["unknown"], 5)
        self.assertEqual(self.emit.call_args.args[:3], ("infra-net-01", "svc:dns-a:address", "warn"))

    def test_retired_endpoint_resolves_registered_check_types(self):
        self.reconcile({"dns-a": {"checks": {"address": "PASS", "udp": "PASS", "tcp": "PASS"}}})
        retired_checks = [call.args[1] for call in self.resolve.call_args_list if "dns-old" in call.args[1]]
        self.assertEqual(retired_checks, ["svc:dns-old:address", "svc:dns-old:udp", "svc:dns-old:tcp"])

    def test_invalid_snapshot_does_not_silently_become_empty_health(self):
        with self.assertRaises(ValueError):
            monitor.reconcile({}, self.endpoints, emit=self.emit, resolve=self.resolve)
        self.emit.assert_not_called()
        self.resolve.assert_not_called()

    def test_delivery_failure_is_counted_for_cycle_failure(self):
        failed = lambda *args, **kwargs: {"delivery_status": "failed", "action": "delivery_failed"}
        report = monitor.reconcile(
            {"endpoints": {"dns-a": {"checks": {"udp": "TIMEOUT"}}}},
            self.endpoints, now=123, emit=failed, resolve=self.resolve,
        )
        self.assertEqual(report["delivery_failures"], 1)

    def test_snapshot_is_private_and_atomic_rejects_symlink_target(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
            root = Path(directory) / "state"
            root.mkdir(mode=0o700)
            output = root / "service-health.json"
            snapshot = {"schema": 1, "endpoints": {}}
            monitor._write_snapshot(output, snapshot)
            self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o600)
            self.assertEqual(json.loads(output.read_text()), snapshot)

            target = Path(directory) / "outside.json"
            target.write_text("preserve")
            output.unlink()
            output.symlink_to(target)
            with self.assertRaises(PermissionError):
                monitor._write_snapshot(output, snapshot)
            self.assertEqual(target.read_text(), "preserve")

    def test_first_run_creates_private_health_state_below_shared_state_root(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
            shared_state = Path(directory) / "state"
            shared_state.mkdir(mode=0o755)
            output = shared_state / "service-health" / "service-health.json"
            monitor._write_snapshot(output, {"schema": 1, "endpoints": {}})
            self.assertEqual(stat.S_IMODE(output.parent.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o600)

    def test_malformed_pending_receipt_is_quarantined_and_new_sampling_continues(self):
        malformed_snapshots = [None, [], "bad", {"endpoints": {"dns-a": None}}]
        for bad_snapshot in malformed_snapshots:
            with self.subTest(snapshot=bad_snapshot), tempfile.TemporaryDirectory(dir=Path.home()) as directory:
                root = Path(directory)
                output = root / "service-health" / "service-health.json"
                receipt_path = monitor._receipt_path(output)
                monitor._write_snapshot(receipt_path, {
                    "schema": 1,
                    "state": "pending",
                    "snapshot": bad_snapshot,
                })
                fresh = {"observer": {"status": "ok"}, "endpoints": {
                    "dns-a": {"status": "UP", "checks": {"address": "PASS", "udp": "PASS", "tcp": "PASS"}},
                }}
                with (patch.object(monitor, "load_toml", return_value={"host": [], "endpoint": self.endpoints}),
                      patch.object(monitor.service_health, "validate_endpoints", return_value=[]),
                      patch.object(monitor.service_health, "endpoint_lifecycle", return_value={}),
                      patch.object(monitor.service_health, "observe", return_value=fresh),
                      patch.object(monitor, "reconcile", return_value={
                          "delivery_failures": 0, "opened_or_refreshed": 0, "resolved": 0, "unknown": 0,
                      })):
                    report = monitor.run(root / "hosts.toml", root / "trust", output)

                self.assertIsNotNone(report["quarantined_receipt"])
                self.assertEqual(monitor._load_receipt(receipt_path)["state"], "complete")
                self.assertTrue((receipt_path.parent / report["quarantined_receipt"]).is_file())
                self.assertEqual(report["endpoint_status"]["dns-a"], "UP")

    def test_snapshot_rejects_symlinked_parent(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
            root = Path(directory)
            safe = root / "safe"
            safe.mkdir(mode=0o700)
            link = root / "redirect"
            link.symlink_to(safe, target_is_directory=True)
            with self.assertRaises(PermissionError):
                monitor._write_snapshot(link / "service-health.json", {"endpoints": {}})

    def test_snapshot_rejects_group_writable_parent(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
            parent = Path(directory) / "state"
            parent.mkdir(mode=0o700)
            parent.chmod(0o770)
            with self.assertRaises(PermissionError):
                monitor._write_snapshot(parent / "service-health.json", {"endpoints": {}})

    def test_platform_temporary_directory_aliases_are_supported(self):
        for alias in (Path("/tmp"), Path("/var")):
            if not alias.is_symlink():
                continue
            if alias.lstat().st_uid != 0:
                continue
            parent = alias / "tmp" if alias == Path("/var") else alias
            if not parent.is_dir():
                continue
            with tempfile.TemporaryDirectory(dir=parent) as directory:
                output = Path(directory) / "service-health.json"
                monitor._write_snapshot(output, {"endpoints": {}})
                self.assertEqual(json.loads(output.read_text()), {"endpoints": {}})

    def test_interrupted_reconcile_is_retried_before_sampling_new_state(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
            root = Path(directory)
            inventory = root / "hosts.toml"
            output = root / "service-health.json"
            first = {"observer": {"status": "ok"}, "endpoints": {"dns-a": {"status": "DOWN"}}}
            second = {"observer": {"status": "ok"}, "endpoints": {"dns-a": {"status": "UP"}}}
            reconcile_calls = []

            def reconcile(snapshot, endpoints):
                reconcile_calls.append(snapshot)
                if len(reconcile_calls) == 1:
                    raise OSError("simulated interruption during reconciliation")
                return {"delivery_failures": 0, "opened_or_refreshed": 0, "resolved": 1, "unknown": 0}

            with (patch.object(monitor, "load_toml", return_value={"host": [], "endpoint": self.endpoints}),
                  patch.object(monitor.service_health, "validate_endpoints", return_value=[]),
                  patch.object(monitor.service_health, "endpoint_lifecycle", return_value={}),
                  patch.object(monitor.service_health, "observe", side_effect=[first, second]),
                  patch.object(monitor, "reconcile", side_effect=reconcile)):
                with self.assertRaises(OSError):
                    monitor.run(inventory, root / "trust", output)
                receipt_path = monitor._receipt_path(output)
                self.assertEqual(monitor._load_receipt(receipt_path)["state"], "pending")

                recovered = monitor.run(inventory, root / "trust", output)

            self.assertEqual(reconcile_calls[1], first)
            self.assertFalse(recovered["pending_reconciliation"])
            self.assertEqual(monitor._load_receipt(monitor._receipt_path(output))["state"], "complete")
            self.assertEqual(reconcile_calls[-1], second)

    def test_delivery_failure_does_not_freeze_new_health_samples(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
            root = Path(directory)
            first = {"observer": {"status": "ok"}, "endpoints": {
                "dns-a": {"status": "DOWN", "checks": {"address": "PASS", "udp": "TIMEOUT", "tcp": "PASS"}},
                "https-a": {"status": "PASS", "checks": {"address": "PASS", "https": "PASS", "tls_expiry": "PASS"}},
            }}
            second = {"observer": {"status": "ok"}, "endpoints": {
                "dns-a": {"status": "UP", "checks": {"address": "PASS", "udp": "PASS", "tcp": "PASS"}},
                "https-a": {"status": "PASS", "checks": {"address": "PASS", "https": "PASS", "tls_expiry": "PASS"}},
            }}
            send = Mock(return_value={"delivery_status": "failed"})
            with (patch.object(monitor, "load_toml", return_value={"host": [], "endpoint": self.endpoints}),
                  patch.object(monitor.service_health, "validate_endpoints", return_value=[]),
                  patch.object(monitor.service_health, "endpoint_lifecycle", return_value={}),
                  patch.object(monitor.service_health, "observe", side_effect=[first, second]),
                  patch.object(monitor.notify, "send", send),
                  patch.object(monitor.notify, "resolve", return_value=True) as resolve):
                first_run = monitor.run(root / "hosts.toml", root / "trust", root / "service-health.json")
                second_run = monitor.run(root / "hosts.toml", root / "trust", root / "service-health.json")

            self.assertEqual(first_run["endpoint_status"]["dns-a"], "DOWN")
            self.assertEqual(first_run["delivery_failures"], 1)
            self.assertFalse(first_run["pending_reconciliation"])
            self.assertEqual(monitor._load_receipt(monitor._receipt_path(root / "service-health.json"))["state"], "complete")
            self.assertEqual(second_run["endpoint_status"]["dns-a"], "UP")
            self.assertGreater(second_run["resolved"], 0)
            self.assertEqual(send.call_count, 1)
            self.assertGreater(resolve.call_count, 0)
            self.assertEqual(json.loads((root / "service-health.json").read_text())["endpoints"]["dns-a"]["status"], "UP")


if __name__ == "__main__":
    unittest.main()
