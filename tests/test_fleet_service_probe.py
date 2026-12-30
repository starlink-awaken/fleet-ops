"""tools/fleet_service_probe.py 对注册表 expose 语义的探测选择契约测试。"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

import fleet_service_probe as fsp  # noqa: E402


class FleetServiceProbeRegistryTest(unittest.TestCase):
    def test_expose_none_is_not_probed_and_active_services_are(self):
        body = '''
[[service]]
name = "retired-service"
expose = "none"
host = "infer-01"
address = "100.68.80.44"
local_port = 11434
protocol = "http"
health_path = "/api/tags"

[[service]]
name = "active-native"
expose = "native"
host = "infer-01"
address = "100.68.80.44"
local_port = 1234
protocol = "http"
health_path = "/v1/models"
'''
        with tempfile.TemporaryDirectory() as td:
            reg = Path(td) / "registry.toml"
            reg.write_text(body, encoding="utf-8")
            probed = []

            def fake_probe(svc):
                probed.append(svc["name"])
                return True, 0.001

            with mock.patch.object(fsp, "REGISTRY", str(reg)), \
                 mock.patch.object(fsp, "probe_service", fake_probe):
                try:
                    count = fsp.refresh()
                finally:
                    pass
            self.assertEqual(probed, ["active-native"])
            self.assertEqual(count, 1)
            with fsp.CACHE_LOCK:
                names = list(fsp.CACHE.keys())
            self.assertEqual(names, ["active-native"])


if __name__ == "__main__":
    unittest.main()
