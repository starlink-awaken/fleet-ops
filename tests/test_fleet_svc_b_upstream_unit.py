"""fleet-svc-b 的 ts-controlplane-upstream-lan.service 单元契约测试。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
UNIT = ROOT / "hosts/fleet-svc-b/systemd/ts-controlplane-upstream-lan.service"


class FleetSvcBUpstreamUnitTests(unittest.TestCase):
    def test_unit_binds_lan_ip_not_any_and_uses_quiet_allow_and_repo_script(self):
        text = UNIT.read_text(encoding="utf-8")
        self.assertIn("/usr/local/bin/ts_controlplane_upstream.py", text)
        self.assertIn("--bind 192.168.77.208", text)
        self.assertNotIn("--bind 0.0.0.0", text)
        self.assertIn("--quiet-allow", text)
        self.assertIn("Restart=always", text)
        # unit 引用的仓内源脚本必须存在
        self.assertTrue((ROOT / "tools/ts_controlplane_proxy.py").is_file())


if __name__ == "__main__":
    unittest.main()
