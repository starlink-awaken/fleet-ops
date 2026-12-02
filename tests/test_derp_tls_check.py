"""derp_tls_check 单元测试: 覆盖全健康、单点失败 warn、双点失败 crit 与证书临期告警。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import derp_tls_check  # noqa: E402


class DerpTlsCheckTests(unittest.TestCase):
    """纯注入探针与 mock notify, 不触碰真实网络与用户态目录。"""

    def test_all_healthy_resolves_alerts_and_writes_state(self):
        def fake_probe(host, port, timeout):
            return {"ok": True, "latency_ms": 20.5, "cert_days_left": 60.0, "error": None}

        with tempfile.TemporaryDirectory() as td:
            sd = Path(td)
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
                out = derp_tls_check.run(notify_on=True, probe_fn=fake_probe, state_dir=sd)

            self.assertEqual(out["ok_count"], 3)
            self.assertEqual(out["failed_count"], 0)
            m_send.assert_not_called()
            resolved = {(c.args[0], c.args[1]) for c in m_resolve.call_args_list}
            self.assertEqual(
                resolved,
                {
                    ("bj-aly", "derp-tls"), ("bj-aly", "derp-cert"),
                    ("tencent-sh", "derp-tls"), ("tencent-sh", "derp-cert"),
                    ("tencent-light-01", "derp-tls"), ("tencent-light-01", "derp-cert"),
                },
            )
            saved = json.loads((sd / "derp_tls.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["ok_count"], 3)
            self.assertEqual(len(saved["endpoints"]), 3)

    def test_single_failure_sends_warn_and_resolves_healthy_peers(self):
        def fake_probe(host, port, timeout):
            if host == "derp-bj.fshwjw.top":
                return {"ok": False, "latency_ms": 21.0, "cert_days_left": None, "error": "ConnectionResetError: [Errno 54]"}
            return {"ok": True, "latency_ms": 30.0, "cert_days_left": 45.0, "error": None}

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
                out = derp_tls_check.run(notify_on=True, probe_fn=fake_probe, state_dir=Path(td))

            self.assertEqual(out["ok_count"], 2)
            self.assertEqual(out["failed_count"], 1)
            m_send.assert_called_once()
            hid, check, sev, msg = m_send.call_args.args
            self.assertEqual((hid, check, sev), ("bj-aly", "derp-tls", "warn"))
            self.assertIn("2/3", msg)
            resolved = {(c.args[0], c.args[1]) for c in m_resolve.call_args_list}
            self.assertEqual(
                resolved,
                {
                    ("tencent-sh", "derp-tls"), ("tencent-sh", "derp-cert"),
                    ("tencent-light-01", "derp-tls"), ("tencent-light-01", "derp-cert"),
                },
            )

    def test_two_failures_escalate_to_crit(self):
        def fake_probe(host, port, timeout):
            if host in ("derp-bj.fshwjw.top", "derp.fshwjw.top"):
                return {"ok": False, "latency_ms": 18.0, "cert_days_left": None, "error": "TimeoutError: timed out"}
            return {"ok": True, "latency_ms": 25.0, "cert_days_left": 30.0, "error": None}

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
                out = derp_tls_check.run(notify_on=True, probe_fn=fake_probe, state_dir=Path(td))

            self.assertEqual(out["failed_count"], 2)
            sent = [(c.args[0], c.args[1], c.args[2]) for c in m_send.call_args_list]
            self.assertEqual(sent, [("bj-aly", "derp-tls", "crit"), ("tencent-sh", "derp-tls", "crit")])
            resolved = {(c.args[0], c.args[1]) for c in m_resolve.call_args_list}
            self.assertEqual(resolved, {("tencent-light-01", "derp-tls"), ("tencent-light-01", "derp-cert")})

    def test_expiring_cert_warns_while_tls_stays_resolved(self):
        def fake_probe(host, port, timeout):
            days = 7.5 if host == "derp.fshwjw.top" else 50.0
            return {"ok": True, "latency_ms": 28.0, "cert_days_left": days, "error": None}

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(derp_tls_check.notify, "send") as m_send, \
                 mock.patch.object(derp_tls_check.notify, "resolve") as m_resolve:
                derp_tls_check.run(notify_on=True, probe_fn=fake_probe, state_dir=Path(td), cert_warn_days=14.0)

            m_send.assert_called_once()
            hid, check, sev, msg = m_send.call_args.args
            self.assertEqual((hid, check, sev), ("tencent-sh", "derp-cert", "warn"))
            self.assertIn("7.5 天后过期", msg)
            resolved = {(c.args[0], c.args[1]) for c in m_resolve.call_args_list}
            self.assertIn(("tencent-sh", "derp-tls"), resolved)
            self.assertNotIn(("tencent-sh", "derp-cert"), resolved)


if __name__ == "__main__":
    unittest.main()
