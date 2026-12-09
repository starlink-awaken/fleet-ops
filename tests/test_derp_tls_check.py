"""derp_tls_check 单元测试: 覆盖全健康、单点失败 warn、双点失败 crit 与证书临期告警。

另有两处与本文件主题直接相关、不可省的自证:
- fake 探针对收到的 ``cert_sha256`` **真断言**(值必须等于工具 DERP_ENDPOINTS 声明的那一个),
  期望值一律从工具取, 本文件不另写一份;
- 夹具地图必须与工具的端点声明同步(工具改了 DERP_ENDPOINTS ⇒ 这里直接报"夹具不同步")。

⚠ 2026-12-09 起 900 与 901 指向**同一台物理中继**(derp.fshwjw.top)⇒ ⇒ 两条端点的
  hostname 相同 ⇒ ⇒ "每个端点都被拨测过"不能再按 hostname 去重断言(那会把两条并成一条),
  这里改成按**拨测调用序列**(host, port, pin)断言。
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import derp_tls_check  # noqa: E402

# 告警主机固定值: run() 默认取 local_host_id()/主机名, 随机器变 ⇒ 断言不可复现。
MAP_HOST = "test-derp-host"

# 生效 DERP 地图的仓内夹具: 形状对齐 tools/derp_tls_check.py 的 node_matches()。
# 为什么不用真机地图: run() 默认 map_reader=read_effective_map 会去调本机 tailscale CLI ——
# 装了 tailscale 的机器上 map_status=OK, 没装的机器(CI/容器)上 map_status=UNAVAILABLE,
# 两种机器给出不同的端点集合与不同的 derp-map 告警 ⇒ 同一份测试在 Linux 与 macOS 结果不同。
#
# 2026-12-09 控制台实改后的形状: 900 与 901 都指 derp.fshwjw.top、无 IPv4;
# 901 的 CertName 用 CN 形式("derp.fshwjw.top"), 900 没有 CertName ⇒ 两者都命中
# node_matches 的"没钉住"那一支。
EFFECTIVE_MAP = {
    "Regions": {
        "900": {
            "RegionID": 900,
            "RegionCode": "shanghai",
            "RegionName": "Shanghai",
            "Nodes": [
                {
                    "Name": "sh1",
                    "RegionID": 900,
                    "HostName": "derp.fshwjw.top",
                    "IPv4": "",
                    "IPv6": "",
                    "CertName": "",
                    "STUNPort": 3478,
                    "DERPPort": 8443,
                }
            ],
        },
        "901": {
            "RegionID": 901,
            "RegionCode": "bjc",
            "RegionName": "Beijing",
            "Nodes": [
                {
                    "Name": "bj",
                    "RegionID": 901,
                    "HostName": "derp.fshwjw.top",
                    "IPv4": "",
                    "IPv6": "",
                    "CertName": "derp.fshwjw.top",
                    "STUNPort": 3478,
                    "DERPPort": 8443,
                }
            ],
        },
    }
}


def fake_map_reader():
    """夹具地图读取器: 恒返回 EFFECTIVE_MAP, 不碰本机 tailscale CLI。"""
    return EFFECTIVE_MAP


# 期望的拨测调用: (hostname, port, cert_sha256), 一条端点一条。
# 期望值从工具的 DERP_ENDPOINTS 取, 不在本文件另写一份 ⇒ 工具改端点时测试跟着变。
# ⚠ 用**列表**而不是按 hostname 建的字典: 900/901 现在同主机, 字典会把两条并成一条。
EXPECTED_CALLS = [
    (str(ep["hostname"]), int(ep["port"]), ep.get("cert_sha256"))
    for ep in derp_tls_check.DERP_ENDPOINTS
]


class DerpTlsCheckTests(unittest.TestCase):
    """纯注入探针/地图与 mock notify, 不触碰真实网络与用户态目录。"""

    def _record_call(self, seen, host, port, cert_sha256):
        """记录本次拨测调用, 并当场断言它是工具声明的那一次。

        工具把端点的 cert_sha256 以关键字透传给探针; 这里断言"收到的钉扎值 = 工具声明的钉扎值",
        于是工具若把钉扎静默丢掉(kwargs 变空), 本测试必红 —— 不再是"接住了就扔"。
        """
        seen.append((host, port, cert_sha256))
        self.assertIn((host, port, cert_sha256), EXPECTED_CALLS, "拨测了 DERP_ENDPOINTS 之外的端点")

    def test_fixture_matches_tool_endpoint_declaration(self):
        """夹具自检: 夹具里的端点集合必须等于工具的 DERP_ENDPOINTS。

        目的: 工具改了端点声明而夹具没跟上时, 报错要直接指向"夹具与工具不同步",
        而不是让别的用例以 `AssertionError: 1 != 2` 这种无意义的形式炸出来。
        """
        endpoints, missing, unsupported = derp_tls_check.select_endpoints(EFFECTIVE_MAP)
        self.assertEqual(missing, [], "夹具少了工具声明的区域")
        self.assertEqual(unsupported, [], "夹具里有工具不支持的区域")
        self.assertEqual(endpoints, list(derp_tls_check.DERP_ENDPOINTS), "夹具与 DERP_ENDPOINTS 不同步")

    def test_all_healthy_resolves_alerts_and_writes_state(self):
        seen: list[tuple[str, int, str | None]] = []

        def fake_probe(host, port, timeout, *, cert_sha256=None):
            self._record_call(seen, host, port, cert_sha256)
            return {"ok": True, "latency_ms": 20.5, "cert_days_left": 60.0, "error": None}

        with tempfile.TemporaryDirectory() as td:
            sd = Path(td)
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
                out = derp_tls_check.run(notify_on=True, probe_fn=fake_probe, state_dir=sd,
                                        map_reader=fake_map_reader, map_alert_host=MAP_HOST)

            self.assertEqual(out["ok_count"], 2)
            self.assertEqual(out["failed_count"], 0)
            # 被拨测的端点集合必须与工具声明一致(防"某个端点根本没被拨测"的静默漏测)
            self.assertEqual(sorted(seen), sorted(EXPECTED_CALLS))
            m_send.assert_not_called()
            resolved = {(c.args[0], c.args[1]) for c in m_resolve.call_args_list}
            self.assertEqual(
                resolved,
                {
                    ("tencent-sh", "derp-tls"), ("tencent-sh", "derp-cert"),
                    (MAP_HOST, "derp-map"),
                },
            )
            saved = json.loads((sd / "derp_tls.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["ok_count"], 2)
            self.assertEqual(len(saved["endpoints"]), 2)

    def test_single_failure_sends_warn_and_does_not_resolve_its_sibling(self):
        """同一台机上的两个 region 只失败一个 ⇒ 告警, 且**不得**被另一个的成功 resolve 掉。

        这是 2026-12-09 的核心回归点: 900 与 901 合并到同一 host_id 之后, 告警键
        (host/check) 会撞车 ⇒ ⇒ 若还"逐端点 resolve", 失败会被静默吞掉。
        """
        seen: list[tuple[str, int, str | None]] = []
        calls = {"n": 0}

        def fake_probe(host, port, timeout, *, cert_sha256=None):
            self._record_call(seen, host, port, cert_sha256)
            calls["n"] += 1
            if calls["n"] == 1:
                return {"ok": False, "latency_ms": 21.0, "cert_days_left": None,
                        "error": "ConnectionResetError: [Errno 54]"}
            return {"ok": True, "latency_ms": 30.0, "cert_days_left": 45.0, "error": None}

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
                out = derp_tls_check.run(notify_on=True, probe_fn=fake_probe, state_dir=Path(td),
                                        map_reader=fake_map_reader, map_alert_host=MAP_HOST)

            self.assertEqual(out["ok_count"], 1)
            self.assertEqual(out["failed_count"], 1)
            self.assertEqual(sorted(seen), sorted(EXPECTED_CALLS))
            m_send.assert_called_once()
            hid, check, sev, msg = m_send.call_args.args
            self.assertEqual((hid, check, sev), ("tencent-sh", "derp-tls", "warn"))
            self.assertIn("1/2", msg)
            # 失败的那台机**不得**被同机另一个 region 的成功 resolve 掉
            resolved = {(c.args[0], c.args[1]) for c in m_resolve.call_args_list}
            self.assertNotIn(("tencent-sh", "derp-tls"), resolved)
            self.assertIn((MAP_HOST, "derp-map"), resolved)

    def test_two_failures_escalate_to_crit(self):
        seen: list[tuple[str, int, str | None]] = []

        def fake_probe(host, port, timeout, *, cert_sha256=None):
            self._record_call(seen, host, port, cert_sha256)
            return {"ok": False, "latency_ms": 18.0, "cert_days_left": None, "error": "TimeoutError: timed out"}

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
                out = derp_tls_check.run(notify_on=True, probe_fn=fake_probe, state_dir=Path(td),
                                        map_reader=fake_map_reader, map_alert_host=MAP_HOST)

            self.assertEqual(out["failed_count"], 2)
            self.assertEqual(sorted(seen), sorted(EXPECTED_CALLS))
            # 同一台机 ⇒ 只发一条聚合告警(crit), 不是两条同键告警
            sent = [(c.args[0], c.args[1], c.args[2]) for c in m_send.call_args_list]
            self.assertEqual(sent, [("tencent-sh", "derp-tls", "crit")])
            # 地图本身健康 ⇒ 只解 derp-map 一条; 失败端点的 derp-tls/derp-cert 不得被解。
            self.assertEqual(m_resolve.call_args_list, [mock.call(MAP_HOST, "derp-map")])

    def test_expiring_cert_warns_while_tls_stays_resolved(self):
        seen: list[tuple[str, int, str | None]] = []

        def fake_probe(host, port, timeout, *, cert_sha256=None):
            self._record_call(seen, host, port, cert_sha256)
            days = 7.5 if host == "derp.fshwjw.top" else 50.0
            return {"ok": True, "latency_ms": 28.0, "cert_days_left": days, "error": None}

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
                derp_tls_check.run(notify_on=True, probe_fn=fake_probe, state_dir=Path(td), cert_warn_days=14.0,
                                   map_reader=fake_map_reader, map_alert_host=MAP_HOST)

            self.assertEqual(sorted(seen), sorted(EXPECTED_CALLS))
            m_send.assert_called_once()
            hid, check, sev, msg = m_send.call_args.args
            self.assertEqual((hid, check, sev), ("tencent-sh", "derp-cert", "warn"))
            self.assertIn("7.5 天后过期", msg)
            resolved = {(c.args[0], c.args[1]) for c in m_resolve.call_args_list}
            self.assertIn(("tencent-sh", "derp-tls"), resolved)
            self.assertNotIn(("tencent-sh", "derp-cert"), resolved)

    def test_unregistered_region_is_filtered_out_and_only_drifts_the_map(self):
        """夹具里多放一个不在 DERP_ENDPOINTS 里的 region ⇒ 不被拨测、不产生端点告警, 只让地图报 DRIFT。

        覆盖的是 select_endpoints() 的 unsupported 分支: 区域在 CUSTOM_REGIONS 范围内但不在册
        ⇒ 记入 unsupported_regions ⇒ map_status=DRIFT ⇒ 只发一条 derp-map 告警,
        该 region 本身不产生任何拨测, 也不产生 derp-tls / derp-cert 端点告警。
        """
        regions = dict(EFFECTIVE_MAP["Regions"])
        regions["903"] = {
            "RegionID": 903,
            "RegionCode": "unregistered",
            "Nodes": [
                {
                    "Name": "x",
                    "RegionID": 903,
                    "HostName": "derp.unregistered.example",
                    "IPv4": "",
                    "IPv6": "",
                    "CertName": "",
                    "STUNPort": 3478,
                    "DERPPort": 8443,
                }
            ],
        }
        drift_map = {"Regions": regions}
        seen: list[tuple[str, int, str | None]] = []

        def fake_probe(host, port, timeout, *, cert_sha256=None):
            self._record_call(seen, host, port, cert_sha256)
            return {"ok": True, "latency_ms": 15.0, "cert_days_left": 40.0, "error": None}

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
                out = derp_tls_check.run(
                    notify_on=True, probe_fn=fake_probe, state_dir=Path(td),
                    map_reader=lambda: drift_map, map_alert_host=MAP_HOST,
                )

            # 未在册的 region: 不被拨测
            self.assertNotIn(("derp.unregistered.example", 8443, None), seen)
            self.assertEqual(sorted(seen), sorted(EXPECTED_CALLS))
            # 地图进入 DRIFT: 未在册区域被记成 unsupported, 在册区域一个不少
            self.assertEqual(out["map_status"], "DRIFT")
            self.assertEqual(out["unsupported_regions"], [903])
            self.assertEqual(out["missing_regions"], [])
            # 只有一条 derp-map 告警(warn: 在册端点仍可用), 且不含任何端点告警
            self.assertEqual([c.args[:2] for c in m_send.call_args_list], [(MAP_HOST, "derp-map")])
            hid, check, sev, msg = m_send.call_args.args
            self.assertEqual((hid, check, sev), (MAP_HOST, "derp-map", "warn"))
            self.assertIn("903", msg)
            # 端点侧照常恢复, 未在册的 region 不在其中
            resolved = {(c.args[0], c.args[1]) for c in m_resolve.call_args_list}
            self.assertEqual(
                resolved,
                {
                    ("tencent-sh", "derp-tls"), ("tencent-sh", "derp-cert"),
                },
            )

    def test_region_outside_custom_regions_is_ignored_entirely(self):
        """不在 CUSTOM_REGIONS 范围内的 region ⇒ 连 DRIFT 都不产生(被 select_endpoints 直接跳过)。

        与上一条的区别: 903 在 range(900,1000) 内 ⇒ 记 unsupported ⇒ 报 DRIFT;
        而 1 不在范围内 ⇒ 直接跳过 ⇒ 既不拨测也不产生任何告警, map_status 仍是 OK。
        """
        regions = dict(EFFECTIVE_MAP["Regions"])
        regions["1"] = {
            "RegionID": 1,
            "RegionCode": "other",
            "Nodes": [
                {
                    "Name": "y",
                    "RegionID": 1,
                    "HostName": "derp.other.example",
                    "IPv4": "",
                    "IPv6": "",
                    "CertName": "",
                    "STUNPort": 3478,
                    "DERPPort": 8443,
                }
            ],
        }
        ignored_map = {"Regions": regions}
        seen: list[tuple[str, int, str | None]] = []

        def fake_probe(host, port, timeout, *, cert_sha256=None):
            self._record_call(seen, host, port, cert_sha256)
            return {"ok": True, "latency_ms": 16.0, "cert_days_left": 41.0, "error": None}

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
                out = derp_tls_check.run(
                    notify_on=True, probe_fn=fake_probe, state_dir=Path(td),
                    map_reader=lambda: ignored_map, map_alert_host=MAP_HOST,
                )

            # 不产生拨测, 也不产生任何告警
            self.assertNotIn(("derp.other.example", 8443, None), seen)
            self.assertEqual(sorted(seen), sorted(EXPECTED_CALLS))
            self.assertEqual(out["map_status"], "OK")
            self.assertEqual(out["unsupported_regions"], [])
            self.assertEqual(out["missing_regions"], [])
            m_send.assert_not_called()
            resolved = {(c.args[0], c.args[1]) for c in m_resolve.call_args_list}
            self.assertEqual(
                resolved,
                {
                    ("tencent-sh", "derp-tls"), ("tencent-sh", "derp-cert"),
                    (MAP_HOST, "derp-map"),
                },
            )

    def test_pinned_region_falls_out_of_probe_set(self):
        """节点形态与在册形态不匹配时(这里是"有 IPv4 却按域名解析"的形态)⇒ 该 region 不被拨测。

        覆盖 node_matches 的"钉住/没钉住"两支: 在册端点没有 cert_sha256 ⇒ 要求节点无 IPv4
        且 CertName ∈ {'', hostname} ⇒ ⇒ 若控制台又写回了 IPv4, 匹配失败 ⇒ 该 region 记入
        unsupported(地图报 DRIFT), 且**不产生**任何端点拨测或端点告警。
        """
        regions = dict(EFFECTIVE_MAP["Regions"])
        nodes = [dict(node) for node in EFFECTIVE_MAP["Regions"]["901"]["Nodes"]]
        nodes[0]["IPv4"] = "43.142.115.242"
        regions["901"] = dict(EFFECTIVE_MAP["Regions"]["901"], Nodes=nodes)
        pinned_map = {"Regions": regions}
        seen: list[tuple[str, int, str | None]] = []

        def fake_probe(host, port, timeout, *, cert_sha256=None):
            self._record_call(seen, host, port, cert_sha256)
            return {"ok": True, "latency_ms": 15.0, "cert_days_left": 40.0, "error": None}

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
                out = derp_tls_check.run(
                    notify_on=True, probe_fn=fake_probe, state_dir=Path(td),
                    map_reader=lambda: pinned_map, map_alert_host=MAP_HOST,
                )

            self.assertEqual(out["map_status"], "DRIFT")
            self.assertEqual(out["unsupported_regions"], [901])
            self.assertEqual(out["missing_regions"], [901])
            # 901 掉出拨测集合 ⇒ 只剩 900 那一条
            self.assertEqual(len(seen), 1)
            self.assertEqual(len(out["endpoints"]), 1)


if __name__ == "__main__":
    unittest.main()
