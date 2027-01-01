import contextlib
import io
import sys
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
TOOL = REPO / "tools" / "check-wg-return-path.sh"
INCIDENT = REPO / "docs" / "INCIDENT-2026-12-18-unit-site-network-outage.md"


def _tool_body() -> str:
    return TOOL.read_text(encoding="utf-8")


class ToolPresenceTests(unittest.TestCase):
    def test_tool_exists_and_is_bash(self):
        self.assertTrue(TOOL.exists(), "tools/check-wg-return-path.sh 必须存在")
        body = _tool_body()
        self.assertTrue(body.startswith("#!/usr/bin/env bash"), "必须有 bash shebang")
        self.assertIn("只读", body, "必须在注释里声明只读性质")

    def test_defaults_match_real_topology(self):
        body = _tool_body()
        self.assertIn("FLEETOPS_WG_SITE_HOST:-exec-host-01", body)
        self.assertIn("FLEETOPS_WG_CLOUD_HOST:-hk-vm", body)
        self.assertIn("FLEETOPS_WG_SITE_PORT:-51996", body)
        self.assertIn("FLEETOPS_WG_CLOUD_PORT:-51820", body)

    def test_exit_codes_documented(self):
        body = _tool_body()
        for code in ("0 = OK", "2 = 单通", "3 = 反向单通", "4 = 无流量", "5 = 前置失败"):
            self.assertIn(code, body, f"退出码 {code} 必须在脚本里写清楚")


class ToolReadOnlyTests(unittest.TestCase):
    """这个工具只能取证, 不能有任何会改状态的动作。"""

    FORBIDDEN = (
        "wg set",
        "wg-quick down",
        "wg-quick up",
        "iptables -A",
        "iptables -I",
        "iptables -D",
        "nft add",
        "nft delete",
        "systemctl restart",
        "systemctl stop",
        "systemctl start",
        "systemctl disable",
        "kill ",
        "reboot",
        "shutdown",
        "rm -rf",
    )

    def test_no_mutating_commands(self):
        body = _tool_body()
        for token in self.FORBIDDEN:
            self.assertNotIn(token, body, f"只读工具里不允许出现 {token!r}")

    def test_remote_capture_writes_nothing_on_remote_host(self):
        body = _tool_body()
        # 远端只允许 tcpdump | awk 就地汇总, 不允许落临时文件
        self.assertIn("2>/dev/null | awk", body)
        self.assertNotIn("tcpdump -nn -l -i any 'udp port $CLOUD_PORT' 2>/dev/null >", body)

    def test_local_temp_files_are_cleaned(self):
        body = _tool_body()
        self.assertIn('rm -f "$TMP_SITE" "$TMP_CLOUD"', body)


class ProbeSelfCheckTests(unittest.TestCase):
    """入站探测必须先过自检, 否则结论不可判。"""

    def test_probe_has_control_selfcheck(self):
        body = _tool_body()
        self.assertIn("CONTROL", body)
        self.assertIn("自检", body)

    def test_probe_distinguishes_open_refused_timeout(self):
        body = _tool_body()
        for token in ("open", "refused", "timeout"):
            self.assertIn(token, body, f"三态判读缺 {token}")
        self.assertIn("Connection refused", body)
        self.assertIn("Connection timed out", body)

    def test_probe_target_is_site_not_cloud(self):
        """曾经的 bug: 探针参数错位, 三行全探云端自己(22 open/80 refused)。"""
        body = _tool_body()
        self.assertIn(
            "sh -c '$PROBE_SCRIPT' _ $SITE_SRC_IP $CLOUD_SELF_IP",
            body,
            "探针必须探站点 IP, 云端自身 IP 只做自检",
        )


class VerdictLogicTests(unittest.TestCase):
    """判定必须对: 抽出脚本内嵌的 python 判定器, 用假数据跑。"""

    def _snippet(self) -> str:
        body = _tool_body()
        start = body.index("python3 -c '") + len("python3 -c '")
        end = body.index('\' "$SITE_RX"', start)
        return body[start:end]

    def _run(self, site_rx, site_age, cloud_in, cloud_src, cloud_out):
        code = compile(self._snippet(), "<verdict>", "exec")
        argv = [str(x) for x in (site_rx, site_age, cloud_in, cloud_src, cloud_out)]
        buf = io.StringIO()
        with mock.patch.object(sys, "argv", ["verdict"] + argv), contextlib.redirect_stdout(buf):
            try:
                exec(code, {"__name__": "__main__"})  # noqa: S102 —— 跑的就是仓内脚本里的那段判定
            except SystemExit as exc:
                return exc.code, buf.getvalue()
        return 0, buf.getvalue()

    def test_bidirectional_is_ok(self):
        rc, out = self._run(1024, 10, 3, 1, 3)
        self.assertEqual(rc, 0)
        self.assertIn("VERDICT=OK", out)

    def test_single_direction_is_exit_2(self):
        rc, out = self._run(0, -1, 6, 1, 6)
        self.assertEqual(rc, 2)
        self.assertIn("VERDICT=SINGLE_DIRECTION", out)

    def test_multiple_source_addresses_flag_wan_rotation(self):
        rc, out = self._run(0, -1, 6, 3, 6)
        self.assertEqual(rc, 2)
        self.assertIn("多 WAN 间轮换", out)

    def test_reverse_only_is_exit_3(self):
        rc, out = self._run(0, -1, 0, 0, 5)
        self.assertEqual(rc, 3)
        self.assertIn("VERDICT=REVERSE_ONLY", out)

    def test_no_traffic_is_exit_4(self):
        rc, out = self._run(0, -1, 0, 0, 0)
        self.assertEqual(rc, 4)
        self.assertIn("VERDICT=NO_TRAFFIC", out)

    def test_stale_handshake_is_not_ok(self):
        """握手很旧 + rx>0 也不能算健康(历史 rx 残留, 不是当前链路)。"""
        rc, out = self._run(4096, 99999, 6, 1, 6)
        self.assertNotEqual(rc, 0)
        self.assertIn("VERDICT=SINGLE_DIRECTION", out)


class IncidentDocLinkTests(unittest.TestCase):
    """根因必须落档, 且文档要引用这个复检工具。"""

    def test_incident_doc_references_tool(self):
        self.assertTrue(INCIDENT.exists())
        body = INCIDENT.read_text(encoding="utf-8")
        self.assertIn("check-wg-return-path.sh", body)

    def test_incident_doc_records_the_conclusion(self):
        body = INCIDENT.read_text(encoding="utf-8")
        self.assertIn("入站", body)
        self.assertIn("CGNAT", body)


if __name__ == "__main__":
    unittest.main()
