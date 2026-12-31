"""classify_services.py 对 expose=none / expected=stopped 不误判 dead 的回归测试。"""
import importlib.util
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location("cls_svc_test", ROOT / "tools" / "classify_services.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ClassifyServicesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load()

    def test_expose_none_is_by_design_without_probing(self):
        svc = {"name": "internal-svc", "expose": "none", "expected": "",
               "address": "100.1.1.1", "local_port": 8080, "vip": "", "vip_port": None}
        with mock.patch.object(self.mod, "probe_once", side_effect=AssertionError("must not probe")), \
             mock.patch.object(self.mod, "probe_node", side_effect=AssertionError("must not probe node")):
            r = self.mod.classify(svc)
        self.assertEqual(r["category"], "by_design")

    def test_expected_stopped_is_by_design(self):
        svc = {"name": "stopped-svc", "expose": "native", "expected": "stopped",
               "address": "100.1.1.1", "local_port": 8080, "vip": "", "vip_port": None}
        with mock.patch.object(self.mod, "probe_once", side_effect=AssertionError("must not probe")):
            r = self.mod.classify(svc)
        self.assertEqual(r["category"], "by_design")

    def test_exposed_service_still_probed_and_dead_detected(self):
        svc = {"name": "public-dead", "expose": "native", "expected": "",
               "address": "100.1.1.1", "local_port": 8080, "vip": "", "vip_port": None}
        with mock.patch.object(self.mod, "probe_once", return_value=False), \
             mock.patch.object(self.mod, "probe_node", return_value=True):
            r = self.mod.classify(svc)
        self.assertEqual(r["category"], "dead")


if __name__ == "__main__":
    unittest.main()
