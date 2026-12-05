"""derp_tls_check 单元测试: 覆盖全健康、单点失败 warn、双点失败 crit 与证书临期告警。"""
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


class DerpTlsCheckTests(unittest.TestCase):
    """纯注入探针/地图与 mock notify, 不触碰真实网络与用户态目录。"""

    def test_all_healthy_resolves_alerts_and_writes_state(self):
        def fake_probe(host, port, timeout, *, cert_sha256=None):
            return {"ok": True, "latency_ms": 20.5, "cert_days_left": 60.0, "error": None}

        with tempfile.TemporaryDirectory() as td:
            sd = Path(td)
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
                out = derp_tls_check.run(notify_on=True, probe_fn=fake_probe, state_dir=sd,
                                        map_reader=fake_map_reader, map_alert_host=MAP_HOST)

            self.assertEqual(out["ok_count"], 2)
            self.assertEqual(out["failed_count"], 0)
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
        def fake_probe(host, port, timeout, *, cert_sha256=None):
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
        def fake_probe(host, port, timeout, *, cert_sha256=None):
            if host in ("120.48.23.127", "derp.fshwjw.top"):
                return {"ok": False, "latency_ms": 18.0, "cert_days_left": None, "error": "TimeoutError: timed out"}
            return {"ok": True, "latency_ms": 25.0, "cert_days_left": 30.0, "error": None}

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
                out = derp_tls_check.run(notify_on=True, probe_fn=fake_probe, state_dir=Path(td),
                                        map_reader=fake_map_reader, map_alert_host=MAP_HOST)

            self.assertEqual(out["failed_count"], 2)
            sent = [(c.args[0], c.args[1], c.args[2]) for c in m_send.call_args_list]
            self.assertEqual(sent, [("bd-bj", "derp-tls", "crit"), ("tencent-sh", "derp-tls", "crit")])
            # 地图本身健康 ⇒ 只解 derp-map 一条; 两个失败端点的 derp-tls/derp-cert 不得被解。
            self.assertEqual(m_resolve.call_args_list, [mock.call(MAP_HOST, "derp-map")])

    def test_expiring_cert_warns_while_tls_stays_resolved(self):
        def fake_probe(host, port, timeout, *, cert_sha256=None):
            days = 7.5 if host == "derp.fshwjw.top" else 50.0
            return {"ok": True, "latency_ms": 28.0, "cert_days_left": days, "error": None}

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
                derp_tls_check.run(notify_on=True, probe_fn=fake_probe, state_dir=Path(td), cert_warn_days=14.0,
                                   map_reader=fake_map_reader, map_alert_host=MAP_HOST)

            m_send.assert_called_once()
            hid, check, sev, msg = m_send.call_args.args
            self.assertEqual((hid, check, sev), ("tencent-sh", "derp-cert", "warn"))
            self.assertIn("7.5 天后过期", msg)
            resolved = {(c.args[0], c.args[1]) for c in m_resolve.call_args_list}
            self.assertIn(("tencent-sh", "derp-tls"), resolved)
            self.assertNotIn(("tencent-sh", "derp-cert"), resolved)


if __name__ == "__main__":
    unittest.main()
