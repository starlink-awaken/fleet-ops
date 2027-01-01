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
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))

NOW = 2000
STAMP = "1970-01-01T00:16:40Z"
CHECKS = ("identity", "management_access", "network_performance", "service_health",
          "monitoring", "updates", "backup_restore")
REFERENCE = "closeouts/node01-baseline.md#management"


def node(hid, *, role="worker", status="active", **fields):
    return {"id": hid, "role": role, "status": status, "reach": "tailnet",
            "tailnet_name": hid + ".example.ts.net", **fields}


def result(status="PASS", **fields):
    return {"status": status, "verified_at": STAMP, "evidence": REFERENCE, **fields}


class MaintenanceCheckTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name)
        self.receipts = self.state / "maintenance"
        self.receipts.mkdir()

    def module(self):
        self.assertTrue((REPO / "tools/maintenance_check.py").is_file(), "缺失运维检查 CLI")
        import maintenance_check
        return maintenance_check

    def report(self, *hosts):
        return self.module().build_report(list(hosts), self.state, NOW)

    def write(self, hid, checks, **overrides):
        (self.receipts / f"{hid}.json").write_text(json.dumps({
            "schema": 1, "host_id": hid, "checks": checks, **overrides,
        }))

    def snapshot(self, **fields):
        (self.state / "state.json").write_text(json.dumps(fields))

    def test_new_and_unregistered_assets_always_have_all_pending_checks(self):
        self.snapshot(ts=1999, hosts={"old": {"state": "up"}})
        hosts = [node("old"), node("new", role="new-device-role", status="proposed"),
                 node("sleeping", status="optional"), node("unregistered", status="unregistered")]
        rows = {row["id"]: row for row in self.report(*hosts)["hosts"]}
        self.assertEqual(set(rows), {h["id"] for h in hosts})
        for row in rows.values():
            self.assertEqual(row["status"], "PENDING")
            self.assertEqual(set(row["checks"]), set(CHECKS))
            self.assertTrue(all(check["status"] == "PENDING" for check in row["checks"].values()))
        self.assertEqual(rows["old"]["reachability"]["sample_status"], "UP")
        self.assertEqual(rows["unregistered"]["reachability"]["entry_status"], "NO_ENTRY")
        self.assertEqual(rows["unregistered"]["reachability"]["sample_status"], "UNSAMPLED")

    def test_stale_and_unknown_samples_are_distinct_from_no_entry(self):
        self.snapshot(ts=1999, collection_scope="partial", selected_host_ids=["recent"],
                      hosts={"old": {"state": "up", "observed_at": 1000},
                             "unknown": {"state": "up"},
                             "recent": {"state": "noaccess", "observed_at": 1999}})
        rows = {row["id"]: row["reachability"] for row in self.report(
            node("old"), node("unknown"), node("recent"), node("absent", status="unregistered")
        )["hosts"]}
        self.assertEqual(rows["old"]["sample_status"], "STALE")
        self.assertEqual(rows["old"]["entry_status"], "DECLARED")
        self.assertEqual(rows["old"]["age_s"], 1000)
        self.assertEqual(rows["unknown"]["sample_status"], "UNKNOWN")
        self.assertEqual(rows["recent"]["sample_status"], "NO_ACCESS")
        self.assertEqual(rows["absent"]["entry_status"], "NO_ENTRY")
        self.assertEqual(rows["absent"]["sample_status"], "UNSAMPLED")

    def test_only_all_seven_checks_pass_and_blocked_keeps_identity_evidence(self):
        partial = {key: result() for key in CHECKS[:-1]}
        self.write("pending", partial)
        self.write("blocked", {**partial, "backup_restore": result("BLOCKED")})
        self.write("passing", {**partial, "backup_restore": result()})
        rows = {row["id"]: row for row in self.report(node("pending"), node("blocked"), node("passing"))["hosts"]}
        self.assertEqual(rows["pending"]["status"], "PENDING")
        self.assertEqual(rows["blocked"]["status"], "BLOCKED")
        self.assertEqual(rows["blocked"]["checks"]["backup_restore"]["status"], "BLOCKED")
        self.assertEqual(rows["passing"]["status"], "PASS")
        self.assertEqual(rows["passing"]["reachability"]["sample_status"], "UNKNOWN")
        encoded = json.dumps(rows["passing"])
        self.assertNotIn(REFERENCE, encoded)
        self.assertIn(STAMP, encoded)

    def test_bad_receipt_schema_time_reference_wrong_id_and_duplicate_key(self):
        self.write("bad-time", {"identity": result(verified_at="2026-11-28")})
        self.write("bad-evidence", {"identity": result(evidence="  ")})
        self.write("bad-host", {}, host_id="other")
        self.write("bad-check", {"arbitrary": result()})
        self.write("good-pending", {"identity": {"status": "PENDING"}})
        (self.receipts / "duplicate.json").write_text(
            '{"schema":1,"host_id":"duplicate","checks":{"identity":{},"identity":{}}}'
        )
        rows = {row["id"]: row for row in self.report(*(node(hid) for hid in (
            "bad-time", "bad-evidence", "bad-host", "bad-check", "good-pending", "duplicate",
        )))["hosts"]}
        for hid in set(rows) - {"good-pending"}:
            self.assertEqual(rows[hid]["status"], "INVALID")
        self.assertEqual(rows["good-pending"]["status"], "PENDING")

    def test_duplicate_inventory_and_unsafe_role_do_not_pass(self):
        self.write("same", {key: result() for key in CHECKS})
        rows = self.report(node("same"), node("same"), node("missing-role", role=""))["hosts"]
        self.assertEqual([row["status"] for row in rows], ["INVALID"] * 3)

    def test_node_types_are_reported_without_changing_maintenance_verdict(self):
        self.write("verified", {key: result() for key in CHECKS})
        report = self.report(node("verified", node_types=["compute", "app"]), node("legacy"))
        verified, legacy = report["hosts"]
        self.assertEqual(verified["node_types"], ["compute", "app"])
        self.assertEqual(verified["status"], "PASS")
        self.assertEqual(legacy["node_types"], [])
        self.assertEqual(legacy["status"], "PENDING")
        self.assertEqual(report["inventory_status"], "OK")

    def test_invalid_node_types_invalidate_inventory_without_leaking_value(self):
        self.write("invalid", {key: result() for key in CHECKS})
        for labels in ("ops", None, [["ops"]], ["undefined"], ["ops", "ops"]):
            with self.subTest(labels=labels):
                report = self.report(node("invalid", node_types=labels))
                row = report["hosts"][0]
                self.assertEqual(report["inventory_status"], "INVALID")
                self.assertEqual(row["status"], "INVALID")
                self.assertEqual(row["error"], "INVALID_NODE_TYPES")
                self.assertEqual(row["receipt_status"], "UNREAD")
                self.assertIsNone(row["node_types"])

    def test_bad_snapshot_reports_unknown_without_invalidating_human_acceptance(self):
        (self.state / "state.json").write_text('{"ts":0,"hosts":[]}')
        self.write("passing", {key: result() for key in CHECKS})
        report = self.report(node("passing"))
        self.assertEqual(report["snapshot_status"], "INVALID")
        self.assertEqual(report["hosts"][0]["reachability"]["sample_status"], "UNKNOWN")
        self.assertEqual(report["hosts"][0]["status"], "PASS")

    def test_symlink_receipt_is_refused(self):
        target = self.state / "foreign.json"
        target.write_text(json.dumps({"schema": 1, "host_id": "node", "checks": {}}))
        (self.receipts / "node.json").symlink_to(target)
        self.assertEqual(self.report(node("node"))["hosts"][0]["status"], "INVALID")

    def test_cli_modes_and_exit_codes(self):
        cli = self.module()
        outputs = {}
        with patch.object(cli, "load_inventory", return_value=[node("node")]), \
                patch.object(cli, "state_dir", return_value=self.state), \
                patch.object(cli.time, "time", return_value=NOW):
            for flags in ((), ("--summary",), ("--json",)):
                with contextlib.redirect_stdout(io.StringIO()) as stdout:
                    self.assertEqual(cli.main(list(flags)), 0)
                outputs[flags] = stdout.getvalue()
            (self.receipts / "node.json").write_text("not-json")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["--summary"]), 2)
        self.assertIn("node", outputs[()])
        self.assertEqual(len(outputs[("--summary",)].splitlines()), 1)
        self.assertEqual(json.loads(outputs[("--json",)])["summary"]["PENDING"], 1)


if __name__ == "__main__":
    unittest.main()
