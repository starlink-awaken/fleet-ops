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
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import derp_map_check

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

# 切换**前**的生效值(2026-12-05 实测; 2026-12-09 控制台改完之后, 它就是现成的漂移样本)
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


def _consistent_effective_from_repo():
    rows = derp_map_check.load_expected(ROOT / "config" / "derp_map.toml")
    regions = {}
    for row in rows:
        rid = row["region_id"]
        node = {
            "Name": row.get("label", f"region-{rid}"),
            "RegionID": rid,
            "HostName": row["hostname"],
            "DERPPort": row.get("port", 8443),
            "STUNPort": 3478,
        }
        if row.get("ipv4"):
            node["IPv4"] = row["ipv4"]
        if row.get("cert_name"):
            node["CertName"] = row["cert_name"]
        regions[str(rid)] = {"RegionID": rid, "Nodes": [node]}
    return {"Regions": regions}


CONSISTENT_EFFECTIVE = _consistent_effective_from_repo()

# 目标值(901 改指 tencent-sh 之后的证书写法): 2026-12-09 控制台实改后用 **CN 形式**,
# 与 region 900 同形 —— 不用 sha256-raw 钉住(理由见 config/derp_map.toml 的说明:
# 钉住那一支要求节点 IPv4 == hostname, 与"按域名解析、无 IPv4"的节点形态不兼容)。
CERT_TARGET = "derp.fshwjw.top"
# 旧 901(bd-bj)的裸 sha256 指纹: 现在只作为"与期望不符 ⇒ 必须报漂移"的对照值。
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
        self.assertEqual(derp_map_check.compare(expected, {"Regions": {"900": EFFECTIVE["Regions"]["900"]}}), [])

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
        expected = [{"region_id": 907, "hostname": "derp.fshwjw.top", "ipv4": "", "cert_name": ""}]
        drift = derp_map_check.compare(expected, EFFECTIVE)
        hits = drift_for(drift, "region")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["region_id"], 907)

    def test_unexpected_custom_region_is_reported(self):
        expected = [{"region_id": 900, "hostname": "derp.fshwjw.top", "ipv4": "", "cert_name": ""}]
        effective = {
            "Regions": {
                "900": {"RegionID": 900, "Nodes": [{"HostName": "derp.fshwjw.top"}]},
                "902": {"RegionID": 902, "Nodes": [{"HostName": "old.example"}]},
                "28": {"RegionID": 28, "Nodes": [{"HostName": "derp28d.tailscale.com"}]},
            }
        }
        drift = derp_map_check.compare(expected, effective)
        self.assertEqual(
            [item for item in drift if item["field"] == "unexpected_region"],
            [{"region_id": 902, "field": "unexpected_region",
              "expected": "(不在仓内期望值)", "actual": "(控制面存在)"}],
        )

    def test_public_region_is_not_treated_as_extra_custom_region(self):
        expected = [{"region_id": 900, "hostname": "derp.fshwjw.top", "ipv4": "", "cert_name": ""}]
        effective = {
            "Regions": {
                "900": {"RegionID": 900, "Nodes": [{"HostName": "derp.fshwjw.top"}]},
                "1": {"RegionID": 1, "Nodes": [{"HostName": "derp1i.tailscale.com"}]},
            }
        }
        self.assertEqual(derp_map_check.compare(expected, effective), [])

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
    def test_repo_config_covers_active_regions_and_pins_906(self):
        expected = derp_map_check.load_expected(ROOT / "config" / "derp_map.toml")
        ids = {row["region_id"] for row in expected}
        self.assertTrue({900, 901, 903, 904, 906}.issubset(ids))
        self.assertNotIn(902, ids)
        by_id = {row["region_id"]: row for row in expected}
        # 900/901 是共享 derp.fshwjw.top 的现役基线，必须保留相同域名形态。
        self.assertEqual(by_id[900]["hostname"], "derp.fshwjw.top")
        self.assertEqual(by_id[900]["ipv4"], "")
        self.assertEqual(by_id[901]["hostname"], "derp.fshwjw.top")
        self.assertEqual(by_id[901]["cert_name"], "derp.fshwjw.top")
        # 906 是新纳管 IP DERP，IP 与 sha256-raw 证书钉扎不可静默丢失。
        self.assertEqual(by_id[906]["hostname"], "82.156.154.76")
        self.assertEqual(by_id[906]["ipv4"], "82.156.154.76")
        self.assertEqual(
            by_id[906]["cert_name"],
            "sha256-raw:f7ce816cf223569a904a9874c2c7a995106e00efd14ca7a991447106e43faa05",
        )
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
        effective = CONSISTENT_EFFECTIVE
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


class DerpMapCliExitCodeTests(unittest.TestCase):
    """CLI 级回归(2026-12-05 最终评审 I-3 / A4-4): 真的跑一次**进程**, 断言退出码。

    工具契约: 0 = 一致, 1 = 控制台漂移(去改控制台), 2 = 读不到(仓内/环境问题,
    别顺着控制台排查)。非 UTF-8 的期望值文件与类型非法的字段都必须落在 2 ——
    落进 1 正好是这个工具被造出来要消灭的那件事: 运维被引到控制台去改没坏的东西。

    ⚠ 用一个假 tailscale CLI(--tailscale 指过去)把"读生效值"这一步变成确定的:
      没有它, CI 上没有 tailscale ⇒ 所有用例都会返回 2, 这条守卫就成了假绿。
    """

    SCRIPT = ROOT / "tools" / "derp_map_check.py"

    def _fake_tailscale(self, root):
        bindir = pathlib.Path(root) / "bin"
        bindir.mkdir(exist_ok=True)
        script = bindir / "tailscale"
        # 空的 Regions ⇒ 期望值里的每个 region 都会被判成漂移 ⇒ 退出码 1
        script.write_text("#!/bin/sh\nprintf '%s\\n' '{\"Regions\": {}}'\n")
        script.chmod(0o755)
        return script

    def _run_cli(self, config_path, tailscale):
        proc = _run_guard.run(
            [sys.executable, str(self.SCRIPT), "--config", str(config_path),
             "--tailscale", str(tailscale)],
            capture_output=True, text=True, timeout=60)
        return proc

    def test_non_utf8_expected_file_exits_two(self):
        """非 UTF-8 的期望值文件 ⇒ 退出码 2(不是 1, 也不是 traceback)。"""
        with tempfile.TemporaryDirectory() as td:
            fake_ts = self._fake_tailscale(td)
            bad = pathlib.Path(td) / "gbk.toml"
            bad.write_bytes('[[region]]\nregion_id = 900\nnote = "中文"\n'.encode("gbk"))
            proc = self._run_cli(bad, fake_ts)
        self.assertEqual(proc.returncode, 2,
                         f"期望退出码 2, 实际 {proc.returncode}; stderr={proc.stderr!r}")
        self.assertIn("UTF-8", proc.stderr)
        self.assertNotIn("DRIFT", proc.stdout)
        self.assertNotIn("Traceback", proc.stderr)

    def test_invalid_field_type_exits_two(self):
        """字段类型非法(ipv4 = 5)⇒ 退出码 2, 绝不能报成"控制台漂移"。"""
        with tempfile.TemporaryDirectory() as td:
            fake_ts = self._fake_tailscale(td)
            bad = pathlib.Path(td) / "badtype.toml"
            bad.write_text(
                '[[region]]\nregion_id = 900\nhostname = "derp.example"\nipv4 = 5\n',
                encoding="utf-8")
            proc = self._run_cli(bad, fake_ts)
        self.assertEqual(proc.returncode, 2,
                         f"期望退出码 2, 实际 {proc.returncode}; stderr={proc.stderr!r}")
        self.assertIn("字段非法", proc.stderr)
        self.assertNotIn("DRIFT", proc.stdout)

    def test_valid_config_reaches_compare_stage(self):
        """对照组: 期望值合法 ⇒ CLI 走到比对阶段(退出码 1 = 控制台漂移)。

        没有这条, 上两条的"退出码 2"可能只是因为读不到生效值 —— 守卫就成了假绿。
        """
        with tempfile.TemporaryDirectory() as td:
            fake_ts = self._fake_tailscale(td)
            good = pathlib.Path(td) / "good.toml"
            good.write_text(
                '[[region]]\nregion_id = 900\nhostname = "derp.example"\nipv4 = ""\n',
                encoding="utf-8")
            proc = self._run_cli(good, fake_ts)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("DRIFT", proc.stdout)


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


class DerpMapCheckAliasAndNotifyTests(unittest.TestCase):
    """`--check` 兼容别名 + `--notify` 的**分键**告警(2026-12-09)。

    为什么要有分键: 退出码 2 = 仓内/环境问题, **不是**控制台漂移 ⇒ ⇒ 告警必须能让人
    一眼分清"去改控制台"与"别去改控制台", 否则就把人引到错的方向上排查。
    """

    CONFIG = str(ROOT / "config" / "derp_map.toml")
    HOST = "test-derp-host"

    CONSISTENT = CONSISTENT_EFFECTIVE

    def _run(self, effective, argv):
        buf = io.StringIO()
        with mock.patch.object(derp_map_check, "effective_map", return_value=effective), \
             mock.patch.object(derp_map_check, "local_host_id", return_value=self.HOST), \
             mock.patch.object(derp_map_check.notify, "send") as m_send, \
             mock.patch.object(derp_map_check.notify, "resolve") as m_resolve, \
             contextlib.redirect_stdout(buf):
            rc = derp_map_check.main(argv)
        return rc, m_send, m_resolve

    def test_check_flag_is_an_accepted_alias(self):
        """--check 必须是**被接受**的别名(早期版本把它当非法参数 ⇒ exit 2)。"""
        rc, m_send, m_resolve = self._run(self.CONSISTENT, ["--config", self.CONFIG, "--check"])
        self.assertEqual(rc, 0)
        rc2, _, _ = self._run(self.CONSISTENT, ["--config", self.CONFIG])
        self.assertEqual(rc2, 0)
        # 带不带 --check 语义完全一样(都是 0 = 一致)
        self.assertEqual(rc, rc2)

    def test_notify_resolves_both_keys_when_consistent(self):
        rc, m_send, m_resolve = self._run(
            self.CONSISTENT, ["--config", self.CONFIG, "--notify"])
        self.assertEqual(rc, 0)
        m_send.assert_not_called()
        resolved = {(c.args[0], c.args[1]) for c in m_resolve.call_args_list}
        self.assertEqual(resolved, {(self.HOST, "derp-map-ssot"), (self.HOST, "derp-map-tool")})

    def test_notify_raises_drift_on_the_console_key_only(self):
        rc, m_send, m_resolve = self._run(EFFECTIVE, ["--config", self.CONFIG, "--notify"])
        self.assertEqual(rc, 1)
        m_send.assert_called_once()
        hid, check, sev, msg = m_send.call_args.args
        self.assertEqual((hid, check), (self.HOST, "derp-map-ssot"))
        self.assertEqual(sev, "warn")
        self.assertIn("901", msg)
        resolved = {(c.args[0], c.args[1]) for c in m_resolve.call_args_list}
        self.assertIn((self.HOST, "derp-map-tool"), resolved)
        self.assertNotIn((self.HOST, "derp-map-ssot"), resolved)

    def test_notify_raises_tool_problem_on_the_tool_key_only(self):
        """退出码 2(读不到生效值)⇒ 只点亮 derp-map-tool, 且文案明说不是控制台漂移。"""
        buf = io.StringIO()
        with mock.patch.object(derp_map_check, "effective_map",
                               side_effect=RuntimeError("tailscale 不可用")), \
             mock.patch.object(derp_map_check, "local_host_id", return_value=self.HOST), \
             mock.patch.object(derp_map_check.notify, "send") as m_send, \
             mock.patch.object(derp_map_check.notify, "resolve") as m_resolve, \
             contextlib.redirect_stderr(buf):
            rc = derp_map_check.main(["--config", self.CONFIG, "--notify"])
        self.assertEqual(rc, 2)
        m_send.assert_called_once()
        hid, check, sev, msg = m_send.call_args.args
        self.assertEqual((hid, check), (self.HOST, "derp-map-tool"))
        self.assertEqual(sev, "crit")
        self.assertIn("不是控制台漂移", msg)
        resolved = {(c.args[0], c.args[1]) for c in m_resolve.call_args_list}
        self.assertNotIn((self.HOST, "derp-map-ssot"), resolved)


if __name__ == "__main__":
    unittest.main()
