"""ops_selfcheck 的凭据卫生契约：凭据**绝不进 argv**。

## 为什么有这条
2026-12-22：网关凭据真正落地（`~/.config/fleet-ops/gateway.auth`）之后，
自检里的 `http_code()` / `get_json()` 会**自动**带上凭据——而它们当时用的是
`curl -u <凭据>`，凭据会出现在**本机 ps 的 argv** 里。
自检是「随时可跑」的工具 ⇒ 这条路径每天都会被打开 ⇒ 必须堵死。

判据：凭据只经 **stdin**（`curl -K -`）传给 curl，不进 argv、不落盘。
（与 `tools/gateway_services_failover.py` 同一口径：凭据走 stdin 是全仓约定。）
"""
from __future__ import annotations

import subprocess
import unittest
from unittest import mock

from tools import ops_selfcheck as sc

TOOL = sc.__file__


class CredentialNeverInArgvTest(unittest.TestCase):
    """凭据不进 argv（-u 是最常见的漏点）。"""

    # ── 1) 源码里不许再有 `curl -u` 的形态 ─────────────────
    def test_source_has_no_dash_u_credential_form(self):
        src = open(TOOL, encoding="utf-8").read()
        self.assertNotIn('"-u"', src,
                         "凭据不许进 argv：curl -u 会让口令出现在 ps 里")
        self.assertNotIn('-u "', src)

    # ── 2) http_code：凭据只经 stdin ───────────────────────
    def test_http_code_feeds_credential_via_stdin(self):
        seen = {}

        def fake_run(cmd, **kw):
            seen["cmd"] = list(cmd)
            seen["input"] = kw.get("input")
            return subprocess.CompletedProcess(cmd, 0, "200", "")

        with mock.patch.object(sc, "_gw_cred", return_value="genesis:TOPSECRET"), \
             mock.patch.object(sc.subprocess, "run", side_effect=fake_run):
            code = sc.http_code("https://gw.example/services")
        self.assertEqual(code, "200")
        self.assertIn("-K", seen["cmd"], "凭据配置必须走 curl 的 stdin（-K -）")
        self.assertNotIn("TOPSECRET", " ".join(seen["cmd"]),
                         "凭据绝不能出现在 argv 里")
        self.assertIn("TOPSECRET", seen["input"], "凭据只经 stdin 传入")

    # ── 3) get_json：凭据只经 stdin ────────────────────────
    def test_get_json_feeds_credential_via_stdin(self):
        seen = {}

        def fake_run(cmd, **kw):
            seen["cmd"] = list(cmd)
            seen["input"] = kw.get("input")
            return subprocess.CompletedProcess(cmd, 0, '{"ok": true}', "")

        with mock.patch.object(sc, "_gw_cred", return_value="genesis:TOPSECRET"), \
             mock.patch.object(sc.subprocess, "run", side_effect=fake_run):
            doc = sc.get_json("https://gw.example/v1/x")
        self.assertEqual(doc, {"ok": True})
        self.assertIn("-K", seen["cmd"])
        self.assertNotIn("TOPSECRET", " ".join(seen["cmd"]))
        self.assertIn("TOPSECRET", seen["input"])


class TransportVsServiceFailureTest(unittest.TestCase):
    """「链路不通」与「网关真的坏了」必须**分开判**。

    ## 为什么
    2026-12-22 实测：家侧→网关 22/8443 整条链路 CLOSED 时，自检把
    `/services` 报成「**网关受保护面有问题**」——那是**归因错误**：
    请求根本没到网关，凭据与受保护面都无从谈起。
    ⇒ 链路层失败（SSH rc≠0）必须单列成 `unreachable`（本轮未核验），
    只有「链路通 + 网关回了非 200」才叫受保护面故障。
    """

    def test_transport_failure_is_unreachable_not_broken(self):
        with mock.patch.object(sc, "ssh_stdin", return_value=(255, "")):
            status, detail = sc.check_protected_path("ops@gw", "https://gw", "genesis:pw")
        self.assertEqual(status, "unreachable")
        self.assertIn("链路", detail)

    def test_non_200_after_successful_transport_is_a_real_failure(self):
        with mock.patch.object(sc, "ssh_stdin", return_value=(0, "body\n__CODE__401")):
            status, detail = sc.check_protected_path("ops@gw", "https://gw", "genesis:pw")
        self.assertEqual(status, "bad", "链路通了但网关拒了 ⇒ 受保护面确实有问题")
        self.assertIn("401", detail)

    def test_200_with_services_list_is_ok(self):
        with mock.patch.object(sc, "ssh_stdin",
                               return_value=(0, '{"services": [1]}\n__CODE__200')):
            status, detail = sc.check_protected_path("ops@gw", "https://gw", "genesis:pw")
        self.assertEqual(status, "ok")
        self.assertIn("1", detail)

    def test_no_credential_is_still_no_credential(self):
        status, detail = sc.check_protected_path("ops@gw", "https://gw", "")
        self.assertEqual(status, "no-credential")


class VipAttributionTest(unittest.TestCase):
    """「没测到」必须与「没问题」分开说（第三处同源归因修正）。

    ## 为什么
    2026-12-22 20:15 实测：家侧 `~/.config/fleet-ops/tskey` **在**、`vip_health.py` **也在**，
    但 vip_health 取 vipServices 收到 **HTTP 401**（同一把 token 对 live ACL 也是 401）
    ⇒ 自检却把它报成「VIP 健康: 跳过（本机无 key 或无 vip_health.py）」
    ⇒ **归因错误**，而且把「VIP 状态本轮不可知」伪装成了一条无害的 info。
    """

    def test_old_misleading_message_is_gone(self):
        src = open(TOOL, encoding="utf-8").read()
        self.assertNotIn("VIP 健康: 跳过（本机无 key 或无 vip_health.py）", src,
                         "「取不到」与「没有 key」必须分开报")

    def test_unverified_is_stated_explicitly(self):
        src = open(TOOL, encoding="utf-8").read()
        self.assertIn("未核验", src, "取不到 VIP 数据时必须明说未核验")

    def test_reason_surfaces_vip_health_stderr(self):
        src = open(TOOL, encoding="utf-8").read()
        self.assertIn("pv.stderr", src, "要把 vip_health 的 stderr 原文带出来（如 HTTP 401）")


if __name__ == "__main__":
    unittest.main()