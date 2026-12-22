import json
import pathlib
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
import sys
sys.path.insert(0, str(ROOT / "tools"))
import derp_fault_domain_audit as audit  # noqa: E402


class DerpFaultDomainTests(unittest.TestCase):
    def test_shared_hostname_and_port_is_reported(self):
        result = audit.audit([
            {"region_id": 900, "hostname": "derp.example", "port": 8443, "host_id": "a"},
            {"region_id": 901, "hostname": "derp.example", "port": 8443, "host_id": "a"},
        ])
        self.assertEqual(result["verdict"], "REVIEW_REQUIRED")
        self.assertEqual(result["shared_fault_domains"][0]["regions"], [900, 901])

    def test_same_hostname_different_port_is_separate(self):
        result = audit.audit([
            {"region_id": 900, "hostname": "derp.example", "port": 8443, "host_id": "a"},
            {"region_id": 901, "hostname": "derp.example", "port": 443, "host_id": "b"},
        ])
        self.assertEqual(result["shared_fault_domains"], [])
        self.assertEqual(result["verdict"], "UNJUDGEABLE")
        self.assertEqual({item["region_id"] for item in result["unjudgeable"]}, {900, 901})

    def test_shared_physical_provider_and_asn_are_reported(self):
        result = audit.audit([
            {"region_id": 900, "hostname": "a.example", "port": 8443,
             "host_id": "host-a", "physical_domain": "rack-a", "provider": "cloud-a", "asn": "AS1"},
            {"region_id": 901, "hostname": "b.example", "port": 9443,
             "host_id": "host-b", "physical_domain": "rack-a", "provider": "cloud-a", "asn": "AS1"},
        ])
        self.assertEqual(result["verdict"], "REVIEW_REQUIRED")
        self.assertEqual(result["shared_physical_domains"][0]["value"], "rack-a")
        self.assertEqual(result["shared_provider_domains"][0]["value"], "cloud-a")
        self.assertEqual(result["shared_asn_domains"][0]["value"], "AS1")

    def test_unknown_metadata_is_not_grouped_as_shared(self):
        result = audit.audit([
            {"region_id": 900, "hostname": "a.example", "port": 8443,
             "physical_domain": "UNKNOWN", "provider": None, "asn": None},
            {"region_id": 901, "hostname": "b.example", "port": 9443,
             "physical_domain": "UNKNOWN", "provider": None, "asn": None},
        ])
        self.assertEqual(result["shared_identity_domains"], [])
        self.assertEqual(result["verdict"], "UNJUDGEABLE")

    def test_fail_on_unjudgeable_returns_four(self):
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "derp.toml"
            p.write_text(
                '[[region]]\nregion_id=900\nhostname="a.example"\nport=8443\n',
                encoding="utf-8",
            )
            self.assertEqual(audit.main(["--config", str(p), "--json", "--fail-on-unjudgeable"]), 4)

    def test_cli_fail_on_shared_returns_two(self):
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "derp.toml"
            p.write_text(
                '[[region]]\nregion_id=900\nhostname="derp.example"\nport=8443\n'
                '[[region]]\nregion_id=901\nhostname="derp.example"\nport=8443\n',
                encoding="utf-8",
            )
            self.assertEqual(audit.main(["--config", str(p), "--json", "--fail-on-shared"]), 2)

    def test_bad_config_is_unjudgeable(self):
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "bad.toml"
            p.write_text("region_id = = 1\n", encoding="utf-8")
            self.assertEqual(audit.main(["--config", str(p), "--json"]), 3)

    def test_live_repository_config_has_proven_fault_domain_metadata(self):
        result = audit.audit(audit.load_regions(ROOT / "config" / "derp_map.toml"))
        self.assertEqual(result["region_count"], 7)
        self.assertEqual(result["verdict"], "REVIEW_REQUIRED")
        self.assertEqual(result["shared_fault_domains"], [{
            "endpoint": "derp.fshwjw.top:8443",
            "regions": [901, 900],
            "host_ids": ["tencent-sh"],
        }])
        self.assertEqual(result["unjudgeable"], [])
        self.assertEqual(result["shared_physical_domains"], [{
            "value": "host:tencent-sh",
            "regions": [901, 900],
            "host_ids": ["tencent-sh"],
        }])
        self.assertEqual(result["shared_provider_domains"], [{
            "value": "Tencent Cloud",
            "regions": [901, 900, 906, 905],
            "host_ids": ["tencent-light-01", "tencent-sh", "tencent-sv"],
        }])
        self.assertEqual(result["shared_asn_domains"], [{
            "value": "45090",
            "regions": [901, 900, 906],
            "host_ids": ["tencent-light-01", "tencent-sh"],
        }])

if __name__ == "__main__":
    unittest.main()
