"""vip_health.py 在 TSKEY 401/缺失时降级本地注册表 VIP 端口探测的契约测试。"""
import importlib.util
import io
import json
import os
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location("vip_health_test", ROOT / "tools" / "vip_health.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class VipHealthFallbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load()

    def test_real_registry_groups_unique_vips_with_tcp_ports(self):
        reg = ROOT / "config" / "tailscale-service-registry.toml"
        vips = self.mod.load_vips_from_registry(str(reg))
        self.assertGreaterEqual(len(vips), 15)
        for v in vips:
            self.assertTrue(v["name"].startswith("svc:"))
            self.assertTrue(v["ports"])
            self.assertEqual(len(v["ports"]), len(set(v["ports"])))

    def test_api_401_falls_back_to_registry_and_labels_source(self):
        fake_reg = [{"name": "svc:alpha", "ports": ["tcp:80"]}, {"name": "svc:beta", "ports": ["tcp:9090"]}]
        err = io.StringIO()
        def fake_probe(name, ports):
            return {"name": name, "tries": [{"port": pt.split(":")[1], "http": 200, "alive": True} for pt in ports], "alive": True}
        with mock.patch.dict(os.environ, {"TSKEY": "expired-key"}, clear=True), \
             mock.patch.object(self.mod, "fetch_vips", side_effect=RuntimeError("HTTP 401")), \
             mock.patch.object(self.mod, "load_vips_from_registry", return_value=fake_reg), \
             mock.patch.object(self.mod, "probe", side_effect=fake_probe), \
             mock.patch("sys.stderr", err), mock.patch("sys.stdout", io.StringIO()):
            with mock.patch("sys.argv", ["vip_health.py", "--json"]):
                rc = self.mod.main()
        self.assertEqual(rc, 0)
        self.assertIn("降级", err.getvalue())
        self.assertIn("HTTP 401", err.getvalue())

    def test_api_ok_uses_api_source_without_fallback(self):
        fake_api = [{"name": "svc:alpha", "ports": ["tcp:3000"]}]
        err = io.StringIO()
        out = io.StringIO()
        def fake_probe(name, ports):
            self.assertEqual(ports, ["tcp:3000"])
            return {"name": name, "tries": [], "alive": True}
        with mock.patch.dict(os.environ, {"TSKEY": "good-key"}, clear=True), \
             mock.patch.object(self.mod, "fetch_vips", return_value=fake_api), \
             mock.patch.object(self.mod, "probe", side_effect=fake_probe), \
             mock.patch("sys.stderr", err), mock.patch("sys.stdout", out):
            with mock.patch("sys.argv", ["vip_health.py", "--json"]):
                rc = self.mod.main()
        self.assertEqual(rc, 0)
        self.assertEqual(err.getvalue(), "")
        data = json.loads(out.getvalue())
        self.assertEqual(data[0]["source"], "tailscale-api")


if __name__ == "__main__":
    unittest.main()
