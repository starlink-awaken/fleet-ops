"""derpMap 期望值与生效值的一致性核对。

背景: 改 Tailscale 控制台的 derpMap 要同批同步四处(derp_tls_check.py 的
DERP_ENDPOINTS、probes.d/derp_tcp.sh、inventory/hosts.toml、config/expiry.toml),
漏一处就出现"仓里说 A、控制台是 B"的静默漂移 ⇒ 把期望值落成一份仓内声明,
用工具对着本机生效值核对。
"""
import contextlib
import io
import pathlib
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import derp_map_check

# 2026-12-05 实测的本机生效值(tailscale debug derp-map)
EFFECTIVE = {
    "Regions": {
        "900": {
            "RegionID": 900, "RegionCode": "shanghai", "RegionName": "Shanghai",
            "Nodes": [{"Name": "sh1", "RegionID": 900, "HostName": "derp.fshwjw.top",
                       "STUNPort": 3478, "DERPPort": 8443}],
        },
        "901": {
            "RegionID": 901, "RegionCode": "bjc", "RegionName": "Beijing",
            "Nodes": [{"Name": "bj", "RegionID": 901, "HostName": "120.48.23.127",
                       "CertName": "sha256-raw:1b06763939ae1115429bca7f1eb55cf1a7c9c962dea37e4fb6ef78805b4d7593",
                       "IPv4": "120.48.23.127", "STUNPort": 3478, "DERPPort": 8443}],
        },
    }
}


class DerpMapCompareTests(unittest.TestCase):
    def test_matching_region_has_no_drift(self):
        expected = [{"region_id": 900, "hostname": "derp.fshwjw.top", "ipv4": "", "cert_name": ""}]
        self.assertEqual(derp_map_check.compare(expected, EFFECTIVE), [])

    def test_hostname_drift_is_reported(self):
        expected = [{"region_id": 901, "hostname": "derp.fshwjw.top", "ipv4": "",
                     "cert_name": "sha256-raw:bd17d60d3b1243450f2b497f6a46fdd2f2c8f534aec76fdbb590b538450458b3"}]
        drift = derp_map_check.compare(expected, EFFECTIVE)
        self.assertTrue(drift)
        self.assertEqual(drift[0]["region_id"], 901)
        self.assertIn("hostname", drift[0]["field"])

    def test_missing_region_is_reported(self):
        expected = [{"region_id": 902, "hostname": "derp.fshwjw.top", "ipv4": "", "cert_name": ""}]
        drift = derp_map_check.compare(expected, EFFECTIVE)
        self.assertEqual(len(drift), 1)
        self.assertEqual(drift[0]["field"], "region")


class DerpMapConfigTests(unittest.TestCase):
    def test_repo_config_exists_and_covers_900_and_901(self):
        expected = derp_map_check.load_expected(ROOT / "config" / "derp_map.toml")
        ids = {row["region_id"] for row in expected}
        self.assertEqual(ids, {900, 901})
        for row in expected:
            self.assertTrue(row["hostname"])


class DerpMapExitCodeTests(unittest.TestCase):
    """退出码语义: 0 = 一致, 1 = 有漂移, 2 = 读不到生效值(环境问题, 不与漂移混为一谈)。

    全部离线: effective_map 被替换掉, 不碰本机 tailscale ⇒ ubuntu CI 上同样成立。
    """

    CONFIG = str(ROOT / "config" / "derp_map.toml")

    def _run(self, effective):
        buf = io.StringIO()
        with mock.patch.object(derp_map_check, "effective_map", return_value=effective), \
                contextlib.redirect_stdout(buf):
            rc = derp_map_check.main(["--config", self.CONFIG])
        return rc, buf.getvalue()

    def test_exit_zero_when_effective_matches_expected(self):
        effective = {"Regions": {
            "900": {"RegionID": 900, "Nodes": [
                {"Name": "sh1", "RegionID": 900, "HostName": "derp.fshwjw.top"}]},
            "901": {"RegionID": 901, "Nodes": [
                {"Name": "bj", "RegionID": 901, "HostName": "derp.fshwjw.top",
                 "CertName": "sha256-raw:bd17d60d3b1243450f2b497f6a46fdd2f2c8f534aec76fdbb590b538450458b3"}]},
        }}
        rc, out = self._run(effective)
        self.assertEqual(rc, 0)
        self.assertNotIn("DRIFT", out)

    def test_exit_one_when_effective_drifts(self):
        rc, out = self._run(EFFECTIVE)
        self.assertEqual(rc, 1)
        self.assertIn("DRIFT 901", out)

    def test_exit_two_when_effective_unreadable(self):
        buf = io.StringIO()
        with mock.patch.object(derp_map_check, "effective_map",
                               side_effect=RuntimeError("tailscale 不可用")), \
                contextlib.redirect_stderr(buf):
            rc = derp_map_check.main(["--config", self.CONFIG])
        self.assertEqual(rc, 2)
        self.assertIn("tailscale 不可用", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
