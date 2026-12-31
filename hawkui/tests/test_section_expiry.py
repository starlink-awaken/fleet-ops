"""Read-only native projection regression; no network/collector calls."""
from pathlib import Path
import importlib.util
import unittest


def projection():
    source = Path(__file__).resolve().parents[1] / "service_health.py"
    spec = importlib.util.spec_from_file_location("hawkui_section_expiry_service_health", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.project_summary


def fixture():
    return {
        "service_health": {"state": "FRESH", "observed_at": 1000,
                           "endpoints": {"fixture": {"status": "PASS", "checks": {"tcp": "PASS"}}}},
        "role_health": {"state": "FRESH", "published_at": 1060,
                        "roles": {"infra-ops-01": {"state": "FRESH", "sampled_at": 1040},
                                  "infra-net-01": {"latest_attempt": {"state": "FRESH", "attempted_at": 1050, "result": "PASS"},
                                                   "last_successful_sample": {"state": "FRESH", "sampled_at": 1060}}}},
        "unit_service_health": {"state": "FRESH", "source": "infra-ops-01", "scope": "unit-lan",
                                "observed_at": 1060, "hosts": {k: {"state": "UNKNOWN"} for k in
                                                              ("exec-host-01", "vm-code-01", "vm-browser-01")}},
        "listener_inventory": {"state": "FRESH", "source": "control-01", "observed_at": 1060,
                               "nodes": {k: {"status": "PASS", "registered": 1, "candidates": 0} for k in
                                         ("infra-ops-01", "infra-net-01")}, "verdict": "PASS"},
    }


class SectionExpiryContract(unittest.TestCase):
    def test_independent_deadlines_from_validated_sibling_timestamps(self):
        project = projection()
        expected = {"role_health": 1700, "unit_service_health": 1720, "listener_inventory": 1720}
        for now in (1659.999, 1660, 1660.001):
            result = project(fixture(), now)
            self.assertEqual(result["section_valid_until_epoch"], expected)
            self.assertEqual(result["state"], "STALE" if now > 1660 else "FRESH")
            self.assertEqual(result["role_health"]["state"], "FRESH")

    def test_noncurrent_or_invalid_child_has_no_current_deadline(self):
        project = projection()
        raw = fixture()
        raw["listener_inventory"]["observed_at"] = 99
        raw["unit_service_health"]["hosts"] = {}
        result = project(raw, 1660.01)
        self.assertEqual(result["listener_inventory"]["state"], "STALE")
        self.assertEqual(result["unit_service_health"]["state"], "UNAVAILABLE")
        self.assertEqual(result["section_valid_until_epoch"], {"role_health": 1700})

    def test_no_siblings_preserves_legacy_response_shape(self):
        project = projection()
        result = project({"service_health": fixture()["service_health"]}, 1600)
        self.assertNotIn("section_valid_until_epoch", result)


if __name__ == "__main__":
    unittest.main()
