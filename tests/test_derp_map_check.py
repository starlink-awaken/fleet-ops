"""derpMap 期望值与生效值的一致性核对。

背景: 改 Tailscale 控制台的 derpMap 要同批同步四处(derp_tls_check.py 的
DERP_ENDPOINTS、probes.d/derp_tcp.sh、inventory/hosts.toml、config/expiry.toml),
漏一处就出现"仓里说 A、控制台是 B"的静默漂移 ⇒ 把期望值落成一份仓内声明,
用工具对着本机生效值核对。

断言约定: 漂移一律"按字段取值"再断言(不依赖 drift 的顺序),
否则"只比对第一个字段"的实现会靠三元组顺序巧合蒙混过关。
全部用例离线: effective_map 被 mock 掉, 不碰本机 tailscale ⇒ ubuntu CI 同样成立。
"""
import contextlib
import io
import pathlib
import sys
import tempfile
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

# 目标值(901 改指 tencent-sh 之后的证书指纹)
CERT_TARGET = "sha256-raw:bd17d60d3b1243450f2b497f6a46fdd2f2c8f534aec76fdbb590b538450458b3"
CERT_CURRENT = "sha256-raw:1b06763939ae1115429bca7f1eb55cf1a7c9c962dea37e4fb6ef78805b4d7593"


def drift_for(drift, field, region_id=None):
    """按字段(可选按 region)取漂移条目 —— 不依赖 drift 列表的顺序。"""
    return [d for d in drift
            if d["field"] == field and (region_id is None or d["region_id"] == region_id)]


def one_region_effective(node, region_id=901):
    """只含一个 region 一个节点的生效值。"""
    return {"Regions": {str(region_id): {"RegionID": region_id, "Nodes": [node]}}}


class DerpMapCompareTests(unittest.TestCase):
    def test_matching_region_has_no_drift(self):
        expected = [{"region_id": 900, "hostname": "derp.fshwjw.top", "ipv4": "", "cert_name": ""}]
        self.assertEqual(derp_map_check.compare(expected, EFFECTIVE), [])

    def test_hostname_drift_is_reported(self):
        expected = [{"region_id": 901, "hostname": "derp.fshwjw.top", "ipv4": "",
                     "cert_name": CERT_TARGET}]
        drift = derp_map_check.compare(expected, EFFECTIVE)
        hits = drift_for(drift, "hostname")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["region_id"], 901)
        self.assertEqual(hits[0]["expected"], "derp.fshwjw.top")
        self.assertEqual(hits[0]["actual"], "120.48.23.127")

    def test_missing_region_is_reported(self):
        expected = [{"region_id": 902, "hostname": "derp.fshwjw.top", "ipv4": "", "cert_name": ""}]
        drift = derp_map_check.compare(expected, EFFECTIVE)
        hits = drift_for(drift, "region")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["region_id"], 902)

    def test_cert_name_drift_is_reported_with_expected_and_actual(self):
        """证书指纹是本工具存在的唯一理由 ⇒ 指纹不符必须报出来。"""
        effective = one_region_effective(
            {"Name": "bj", "RegionID": 901, "HostName": "derp.fshwjw.top",
             "CertName": CERT_CURRENT})
        expected = [{"region_id": 901, "hostname": "derp.fshwjw.top", "ipv4": "",
                     "cert_name": CERT_TARGET}]
        drift = derp_map_check.compare(expected, effective)
        hits = drift_for(drift, "cert_name")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["region_id"], 901)
        self.assertEqual(hits[0]["expected"], CERT_TARGET)
        self.assertEqual(hits[0]["actual"], CERT_CURRENT)

    def test_ipv4_drift_is_reported_when_effective_has_ipv4_but_expected_empty(self):
        effective = one_region_effective(
            {"Name": "bj", "RegionID": 901, "HostName": "derp.fshwjw.top",
             "IPv4": "120.48.23.127", "CertName": CERT_TARGET})
        expected = [{"region_id": 901, "hostname": "derp.fshwjw.top", "ipv4": "",
                     "cert_name": CERT_TARGET}]
        drift = derp_map_check.compare(expected, effective)
        hits = drift_for(drift, "ipv4")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["expected"], "")
        self.assertEqual(hits[0]["actual"], "120.48.23.127")

    def test_ipv4_drift_is_reported_when_expected_has_ipv4_but_effective_missing(self):
        effective = one_region_effective(
            {"Name": "bj", "RegionID": 901, "HostName": "derp.fshwjw.top",
             "CertName": CERT_TARGET})
        expected = [{"region_id": 901, "hostname": "derp.fshwjw.top", "ipv4": "120.48.23.127",
                     "cert_name": CERT_TARGET}]
        drift = derp_map_check.compare(expected, effective)
        hits = drift_for(drift, "ipv4")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["expected"], "120.48.23.127")
        self.assertEqual(hits[0]["actual"], "")

    def test_cert_name_drift_is_reported_when_effective_missing_cert(self):
        effective = one_region_effective(
            {"Name": "bj", "RegionID": 901, "HostName": "derp.fshwjw.top"})
        expected = [{"region_id": 901, "hostname": "derp.fshwjw.top", "ipv4": "",
                     "cert_name": CERT_TARGET}]
        drift = derp_map_check.compare(expected, effective)
        hits = drift_for(drift, "cert_name")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["expected"], CERT_TARGET)
        self.assertEqual(hits[0]["actual"], "")

    def test_field_absent_on_both_sides_is_not_drift(self):
        """期望为空 + 生效也没有 ⇒ 是一致的, 不是漏检。"""
        effective = one_region_effective(
            {"Name": "sh1", "RegionID": 900, "HostName": "derp.fshwjw.top"}, region_id=900)
        expected = [{"region_id": 900, "hostname": "derp.fshwjw.top", "ipv4": "", "cert_name": ""}]
        drift = derp_map_check.compare(expected, effective)
        self.assertEqual(drift_for(drift, "ipv4"), [])
        self.assertEqual(drift_for(drift, "cert_name"), [])
        self.assertEqual(drift, [])

    def test_each_field_drift_is_reported_independently(self):
        """三个字段同时不符 ⇒ 三条独立漂移, 互不吞并。"""
        effective = one_region_effective(
            {"Name": "bj", "RegionID": 901, "HostName": "120.48.23.127",
             "IPv4": "120.48.23.127", "CertName": CERT_CURRENT})
        expected = [{"region_id": 901, "hostname": "derp.fshwjw.top", "ipv4": "",
                     "cert_name": CERT_TARGET}]
        drift = derp_map_check.compare(expected, effective)
        for field in ("hostname", "ipv4", "cert_name"):
            self.assertEqual(len(drift_for(drift, field)), 1, f"{field} 漂移没有独立报出")
        self.assertEqual(len(drift), 3)


class DerpMapConfigTests(unittest.TestCase):
    def test_repo_config_exists_and_covers_900_and_901(self):
        expected = derp_map_check.load_expected(ROOT / "config" / "derp_map.toml")
        ids = {row["region_id"] for row in expected}
        self.assertEqual(ids, {900, 901})
        for row in expected:
            self.assertTrue(row["hostname"])

    def test_missing_config_raises_expected_config_error(self):
        with tempfile.TemporaryDirectory() as td:
            missing = pathlib.Path(td) / "nope.toml"
            with self.assertRaises(derp_map_check.ExpectedConfigError) as ctx:
                derp_map_check.load_expected(missing)
        self.assertIn("期望值文件读不到", str(ctx.exception))

    def test_invalid_toml_raises_expected_config_error(self):
        with tempfile.TemporaryDirectory() as td:
            bad = pathlib.Path(td) / "bad.toml"
            bad.write_text("region_id = = 1\n", encoding="utf-8")
            with self.assertRaises(derp_map_check.ExpectedConfigError) as ctx:
                derp_map_check.load_expected(bad)
        self.assertIn("TOML 非法", str(ctx.exception))


class DerpMapExitCodeTests(unittest.TestCase):
    """退出码语义: 0 = 一致, 1 = 有漂移, 2 = 读不到期望值/读不到生效值(环境或配置问题)。

    全部离线: effective_map 被替换掉, 不碰本机 tailscale ⇒ ubuntu CI 上同样成立。
    """

    CONFIG = str(ROOT / "config" / "derp_map.toml")

    def _run(self, effective):
        buf = io.StringIO()
        with mock.patch.object(derp_map_check, "effective_map", return_value=effective), \
                contextlib.redirect_stdout(buf):
            rc = derp_map_check.main(["--config", self.CONFIG])
        return rc, buf.getvalue()

    def _run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = derp_map_check.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_exit_zero_when_effective_matches_expected(self):
        effective = {"Regions": {
            "900": {"RegionID": 900, "Nodes": [
                {"Name": "sh1", "RegionID": 900, "HostName": "derp.fshwjw.top"}]},
            "901": {"RegionID": 901, "Nodes": [
                {"Name": "bj", "RegionID": 901, "HostName": "derp.fshwjw.top",
                 "CertName": CERT_TARGET}]},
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

    def test_exit_two_when_expected_config_missing(self):
        """期望值文件读不到 ⇒ 2, 且绝不能报成"控制台漂移"。"""
        with tempfile.TemporaryDirectory() as td:
            missing = str(pathlib.Path(td) / "nope.toml")
            rc, out, err = self._run_cli(["--config", missing])
        self.assertEqual(rc, 2)
        self.assertIn("期望值文件读不到", err)
        self.assertNotIn("DRIFT", out)

    def test_exit_two_when_expected_config_invalid_toml(self):
        with tempfile.TemporaryDirectory() as td:
            bad = pathlib.Path(td) / "bad.toml"
            bad.write_text("region_id = = 1\n", encoding="utf-8")
            rc, out, err = self._run_cli(["--config", str(bad)])
        self.assertEqual(rc, 2)
        self.assertIn("TOML 非法", err)
        self.assertNotIn("DRIFT", out)

    def test_exit_two_when_expected_config_has_no_region(self):
        """期望集为空 ⇒ 什么都没检查却报一致是假绿灯 ⇒ 2。"""
        with tempfile.TemporaryDirectory() as td:
            empty = pathlib.Path(td) / "empty.toml"
            empty.write_text("# 没有 [[region]]\n", encoding="utf-8")
            rc, out, err = self._run_cli(["--config", str(empty)])
        self.assertEqual(rc, 2)
        self.assertIn("[[region]]", err)
        self.assertNotIn("DRIFT", out)
        self.assertEqual(out, "")


class DerpMapTailscalePathTests(unittest.TestCase):
    """tailscale CLI 路径必须在【调用时】解析, 不能在导入期定死。"""

    CONFIG = str(ROOT / "config" / "derp_map.toml")

    def test_resolve_prefers_path_lookup(self):
        with mock.patch.object(derp_map_check.shutil, "which", return_value="/usr/bin/tailscale"):
            self.assertEqual(derp_map_check.resolve_tailscale(), "/usr/bin/tailscale")

    def test_resolve_falls_back_to_local_bin(self):
        with mock.patch.object(derp_map_check.shutil, "which", return_value=None):
            self.assertEqual(derp_map_check.resolve_tailscale(),
                             str(pathlib.Path.home() / ".local/bin/tailscale"))

    def test_effective_map_resolves_binary_at_call_time(self):
        proc = mock.Mock(returncode=0, stdout='{"Regions": {}}', stderr="")
        with mock.patch.object(derp_map_check, "resolve_tailscale",
                               return_value="/auto/tailscale"), \
                mock.patch.object(derp_map_check.subprocess, "run", return_value=proc) as run:
            out = derp_map_check.effective_map()
        self.assertEqual(out, {"Regions": {}})
        self.assertEqual(run.call_args[0][0], ["/auto/tailscale", "debug", "derp-map"])

    def test_explicit_tailscale_argument_wins(self):
        with mock.patch.object(derp_map_check, "resolve_tailscale",
                               return_value="/auto/tailscale"), \
                mock.patch.object(derp_map_check, "effective_map",
                                  return_value=EFFECTIVE) as eff, \
                contextlib.redirect_stdout(io.StringIO()):
            rc = derp_map_check.main(["--config", self.CONFIG, "--tailscale", "/explicit/tailscale"])
        self.assertEqual(rc, 1)
        self.assertEqual(eff.call_args[0][0], "/explicit/tailscale")

    def test_main_leaves_binary_unset_when_not_given(self):
        """不给 --tailscale 时不预先定死 ⇒ 由 effective_map 在调用时解析。"""
        with mock.patch.object(derp_map_check, "effective_map",
                               return_value=EFFECTIVE) as eff, \
                contextlib.redirect_stdout(io.StringIO()):
            derp_map_check.main(["--config", self.CONFIG])
        self.assertIsNone(eff.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
