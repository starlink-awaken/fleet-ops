"""derp_tls_check 单元测试: 覆盖全健康、单点失败 warn、双点失败 crit 与证书临期告警。

另有两处与本文件主题直接相关、不可省的自证:
- fake 探针对收到的 ``cert_sha256`` **真断言**(值必须等于工具 DERP_ENDPOINTS 声明的那一个),
  期望值一律从工具取, 本文件不另写一份;
- 夹具地图必须与工具的端点声明同步(工具改了 DERP_ENDPOINTS ⇒ 这里直接报"夹具不同步")。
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
                    "HostName": "120.48.23.127",
                    "IPv4": "120.48.23.127",
                    "IPv6": "",
                    "CertName": "sha256-raw:1b06763939ae1115429bca7f1eb55cf1a7c9c962dea37e4fb6ef78805b4d7593",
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


# 期望的证书钉扎值: 主机名 → 钉扎值(无钉扎的端点为 None)。
# 期望值从工具的 DERP_ENDPOINTS 取, 不在本文件另写一份 ⇒ 工具改端点时测试跟着变。
EXPECTED_PIN_BY_HOST = {
    ep["hostname"]: ep.get("cert_sha256") for ep in derp_tls_check.DERP_ENDPOINTS
}


class DerpTlsCheckTests(unittest.TestCase):
    """纯注入探针/地图与 mock notify, 不触碰真实网络与用户态目录。"""

    def _record_pin(self, seen, host, cert_sha256):
        """记录本次拨测收到的证书钉扎值, 并当场断言它等于工具声明的那一个。

        工具把端点的 cert_sha256 以关键字透传给探针; 这里断言"收到的钉扎值 = 工具声明的钉扎值",
        于是工具若把钉扎静默丢掉(kwargs 变空), 本测试必红 —— 不再是"接住了就扔"。
        """
        seen[host] = cert_sha256
        self.assertIn(host, EXPECTED_PIN_BY_HOST, "拨测了 DERP_ENDPOINTS 之外的端点")
        self.assertEqual(
            cert_sha256,
            EXPECTED_PIN_BY_HOST[host],
            f"端点 {host} 收到的 cert_sha256={cert_sha256!r}, "
            f"期望 {EXPECTED_PIN_BY_HOST[host]!r}",
        )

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
        seen: dict[str, str | None] = {}

        def fake_probe(host, port, timeout, *, cert_sha256=None):
            self._record_pin(seen, host, cert_sha256)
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
            self.assertEqual(set(seen), set(EXPECTED_PIN_BY_HOST))
            m_send.assert_not_called()
            resolved = {(c.args[0], c.args[1]) for c in m_resolve.call_args_list}
            self.assertEqual(
                resolved,
                {
                    ("bd-bj", "derp-tls"), ("bd-bj", "derp-cert"),
                    ("tencent-sh", "derp-tls"), ("tencent-sh", "derp-cert"),
                    (MAP_HOST, "derp-map"),
                },
            )
            saved = json.loads((sd / "derp_tls.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["ok_count"], 2)
            self.assertEqual(len(saved["endpoints"]), 2)

    def test_single_failure_sends_warn_and_resolves_healthy_peers(self):
        seen: dict[str, str | None] = {}

        def fake_probe(host, port, timeout, *, cert_sha256=None):
            self._record_pin(seen, host, cert_sha256)
            if host == "120.48.23.127":
                return {"ok": False, "latency_ms": 21.0, "cert_days_left": None, "error": "ConnectionResetError: [Errno 54]"}
            return {"ok": True, "latency_ms": 30.0, "cert_days_left": 45.0, "error": None}

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
                out = derp_tls_check.run(notify_on=True, probe_fn=fake_probe, state_dir=Path(td),
                                        map_reader=fake_map_reader, map_alert_host=MAP_HOST)

            self.assertEqual(out["ok_count"], 1)
            self.assertEqual(out["failed_count"], 1)
            self.assertEqual(set(seen), set(EXPECTED_PIN_BY_HOST))
            m_send.assert_called_once()
            hid, check, sev, msg = m_send.call_args.args
            self.assertEqual((hid, check, sev), ("bd-bj", "derp-tls", "warn"))
            self.assertIn("1/2", msg)
            resolved = {(c.args[0], c.args[1]) for c in m_resolve.call_args_list}
            self.assertEqual(
                resolved,
                {
                    ("tencent-sh", "derp-tls"), ("tencent-sh", "derp-cert"),
                    (MAP_HOST, "derp-map"),
                },
            )

    def test_two_failures_escalate_to_crit(self):
        seen: dict[str, str | None] = {}

        def fake_probe(host, port, timeout, *, cert_sha256=None):
            self._record_pin(seen, host, cert_sha256)
            if host in ("120.48.23.127", "derp.fshwjw.top"):
                return {"ok": False, "latency_ms": 18.0, "cert_days_left": None, "error": "TimeoutError: timed out"}
            return {"ok": True, "latency_ms": 25.0, "cert_days_left": 30.0, "error": None}

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
                out = derp_tls_check.run(notify_on=True, probe_fn=fake_probe, state_dir=Path(td),
                                        map_reader=fake_map_reader, map_alert_host=MAP_HOST)

            self.assertEqual(out["failed_count"], 2)
            self.assertEqual(set(seen), set(EXPECTED_PIN_BY_HOST))
            sent = [(c.args[0], c.args[1], c.args[2]) for c in m_send.call_args_list]
            self.assertEqual(sent, [("bd-bj", "derp-tls", "crit"), ("tencent-sh", "derp-tls", "crit")])
            # 地图本身健康 ⇒ 只解 derp-map 一条; 两个失败端点的 derp-tls/derp-cert 不得被解。
            self.assertEqual(m_resolve.call_args_list, [mock.call(MAP_HOST, "derp-map")])

    def test_expiring_cert_warns_while_tls_stays_resolved(self):
        seen: dict[str, str | None] = {}

        def fake_probe(host, port, timeout, *, cert_sha256=None):
            self._record_pin(seen, host, cert_sha256)
            days = 7.5 if host == "derp.fshwjw.top" else 50.0
            return {"ok": True, "latency_ms": 28.0, "cert_days_left": days, "error": None}

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
                derp_tls_check.run(notify_on=True, probe_fn=fake_probe, state_dir=Path(td), cert_warn_days=14.0,
                                   map_reader=fake_map_reader, map_alert_host=MAP_HOST)

            self.assertEqual(set(seen), set(EXPECTED_PIN_BY_HOST))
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
        seen: dict[str, str | None] = {}

        def fake_probe(host, port, timeout, *, cert_sha256=None):
            self._record_pin(seen, host, cert_sha256)
            return {"ok": True, "latency_ms": 15.0, "cert_days_left": 40.0, "error": None}

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
                out = derp_tls_check.run(
                    notify_on=True, probe_fn=fake_probe, state_dir=Path(td),
                    map_reader=lambda: drift_map, map_alert_host=MAP_HOST,
                )

            # 未在册的 region: 不被拨测
            self.assertNotIn("derp.unregistered.example", seen)
            self.assertEqual(set(seen), set(EXPECTED_PIN_BY_HOST))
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
                    ("bd-bj", "derp-tls"), ("bd-bj", "derp-cert"),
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
        seen: dict[str, str | None] = {}

        def fake_probe(host, port, timeout, *, cert_sha256=None):
            self._record_pin(seen, host, cert_sha256)
            return {"ok": True, "latency_ms": 16.0, "cert_days_left": 41.0, "error": None}

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
                out = derp_tls_check.run(
                    notify_on=True, probe_fn=fake_probe, state_dir=Path(td),
                    map_reader=lambda: ignored_map, map_alert_host=MAP_HOST,
                )

            # 不产生拨测, 也不产生任何告警
            self.assertNotIn("derp.other.example", seen)
            self.assertEqual(set(seen), set(EXPECTED_PIN_BY_HOST))
            self.assertEqual(out["map_status"], "OK")
            self.assertEqual(out["unsupported_regions"], [])
            self.assertEqual(out["missing_regions"], [])
            m_send.assert_not_called()
            resolved = {(c.args[0], c.args[1]) for c in m_resolve.call_args_list}
            self.assertEqual(
                resolved,
                {
                    ("bd-bj", "derp-tls"), ("bd-bj", "derp-cert"),
                    ("tencent-sh", "derp-tls"), ("tencent-sh", "derp-cert"),
                    (MAP_HOST, "derp-map"),
                },
            )


if __name__ == "__main__":
    unittest.main()
