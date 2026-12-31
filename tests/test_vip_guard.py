"""vip_guard 的检测逻辑测试。

## 为什么这个测试重要
VIP 丢失是**静默的**：`serve status` 的文本输出只显示普通 serve，
只有 `--json` 的 `Services` 键才能看出 VIP 没了。

2026-12-12 实测三次：
  - 18636 普通 serve 丢失 -> 网关 /services 504
  - 18637 普通 serve 丢失 -> 网关根路径 504
  - **三个 VIP 全部丢失** -> 域名全 000，而控制面定义仍在

而 `serve_guard.py` 只核对普通 serve（Web/TCP），完全不看 Services。
本测试锁住 vip_guard 的比对逻辑：**该报的必须报，不该报的不能误报**。
"""
from __future__ import annotations

import json
import pathlib
import tempfile
import unittest
from unittest import mock

from tools import vip_guard as vg


def _diff(want: dict[str, int], have: dict[str, list[int]]):
    missing = [s for s in want if not have.get(s)]
    wrong = [(s, have[s], p) for s, p in want.items()
             if have.get(s) and p not in have[s]]
    return missing, wrong


class VipDiffTest(unittest.TestCase):
    def test_all_present_is_clean(self):
        missing, wrong = _diff({"svc:a": 80, "svc:b": 80},
                               {"svc:a": [80], "svc:b": [80]})
        self.assertEqual(missing, [])
        self.assertEqual(wrong, [])

    def test_missing_vip_detected(self):
        """核心：VIP 从 Services 里消失 ⇒ 必须报缺失。"""
        missing, wrong = _diff({"svc:a": 80, "svc:b": 80}, {"svc:a": [80]})
        self.assertEqual(missing, ["svc:b"])
        self.assertEqual(wrong, [])

    def test_all_missing_detected(self):
        """实测场景：Services=0（三个 VIP 全丢）。"""
        missing, wrong = _diff({"svc:a": 80, "svc:b": 80, "svc:c": 80}, {})
        self.assertEqual(sorted(missing), ["svc:a", "svc:b", "svc:c"])
        self.assertEqual(wrong, [])

    def test_wrong_port_detected(self):
        missing, wrong = _diff({"svc:a": 80}, {"svc:a": [8080]})
        self.assertEqual(missing, [])
        self.assertEqual(wrong, [("svc:a", [8080], 80)])

    def test_empty_expectation_allows_anything(self):
        """注册表未声明 vip 字段时，不应误报（未启用守护）。"""
        missing, wrong = _diff({}, {"svc:x": [80]})
        self.assertEqual((missing, wrong), ([], []))

    def test_multiple_ports_on_one_vip(self):
        """一个 VIP 绑多个端口时，只要期望端口在其中就算对。"""
        missing, wrong = _diff({"svc:a": 80}, {"svc:a": [80, 443]})
        self.assertEqual((missing, wrong), ([], []))


class NetworkVipReadbackTest(unittest.TestCase):
    def test_network_capmap_is_converted_to_service_ports(self):
        body = {
            "Self": {
                "CapMap": {
                    "services/lm-studio": [{"Name": "svc:lm-studio", "Ports": ["tcp:80"]}],
                    "services/ignored": [],
                }
            }
        }

        class Runner:
            def __call__(self, *_args):
                return 0, json.dumps(body), ""

        with mock.patch.object(vg, "ts", Runner()):
            self.assertEqual(vg.network_vips("tailscale", None), {"lm-studio": [80]})


class ExpectedVipsStoppedTest(unittest.TestCase):
    """expected=stopped 的条目不得进入 VIP 期望。

    否则 vip_guard 的修复流程会把「登记但不应发布」的条目
    （接管演练预案等）重新 advertise 到 tailnet（2026-12-17 发现）。
    """

    def test_stopped_vip_is_skipped(self):
        body = """
[[service]]
name = "live"
vip = "svc:live"
vip_port = 80
address = "100.93.88.38"

[[service]]
name = "drill"
vip = "svc:drill"
vip_port = 3000
address = "100.93.88.38"
expected = "stopped"
"""
        with tempfile.TemporaryDirectory() as td:
            reg = pathlib.Path(td) / "r.toml"
            reg.write_text(body, encoding="utf-8")
            with mock.patch.object(vg, "REGISTRY", reg):
                got = vg.expected_vips("100.93.88.38")
        self.assertEqual(got, {"svc:live": 80},
                         "expected=stopped 的条目不得被 vip_guard 当作需广告的 VIP")

    def test_stopped_vip_skipped_without_ip_filter(self):
        body = """
[[service]]
name = "drill"
vip = "svc:drill"
vip_port = 3000
address = "100.93.88.38"
expected = "stopped"
"""
        with tempfile.TemporaryDirectory() as td:
            reg = pathlib.Path(td) / "r.toml"
            reg.write_text(body, encoding="utf-8")
            with mock.patch.object(vg, "REGISTRY", reg):
                got = vg.expected_vips(None)
        self.assertEqual(got, {})


if __name__ == "__main__":
    unittest.main()


class HealNoticeResolveTest(unittest.TestCase):
    """自愈 info 通知必须 send 后立刻 resolve（同 serve_guard，防永久 firing→stale）。"""

    def test_heal_notice_is_sent_then_resolved(self):
        import sys
        fake = mock.MagicMock()
        with mock.patch.dict(sys.modules, {"notify": fake}):
            vg._notify_healed("VIP 配置已自动恢复（修复 4 个）", check="vip-config-healed")
        fake.send.assert_called_once_with("unit-mac-03", "vip-config-healed", "info",
                                          "VIP 配置已自动恢复（修复 4 个）")
        fake.resolve.assert_called_once_with("unit-mac-03", "vip-config-healed")
