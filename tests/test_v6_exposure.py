"""v6_exposure 纯函数测试: 多探测点证据合成语义(open 优先/全票 closed/混合 unknown)。"""
import sys
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import v6_exposure  # noqa: E402


class MergePortStatusTests(unittest.TestCase):
    def setUp(self):
        self.ports = [22, 80]

    def test_any_open_wins(self):
        by_v = {"sv": {"22": "open", "80": "closed"}, "hk": {"22": "closed", "80": "closed"}}
        m = v6_exposure.merge_port_status(by_v, self.ports)
        self.assertEqual(m["22"], "open")   # 任一 open 即暴露, 不能被另一点的 closed 稀释

    def test_unanimous_closed(self):
        by_v = {"sv": {"22": "closed", "80": "closed"}, "hk": {"22": "closed", "80": "closed"}}
        m = v6_exposure.merge_port_status(by_v, self.ports)
        self.assertEqual(m["22"], "closed")
        self.assertEqual(m["80"], "closed")

    def test_mixed_closed_unknown_is_unknown(self):
        # DROP+RST 混合防火墙: 一点见 closed 一点见 unknown → 不能宣称 closed(不猜)
        by_v = {"sv": {"22": "closed", "80": "closed"}, "hk": {"22": "unknown", "80": "unknown"}}
        m = v6_exposure.merge_port_status(by_v, self.ports)
        self.assertEqual(m["22"], "unknown")

    def test_response_re_accepts_unknown(self):
        # review 修复回归锚: unknown 行必须被协议匹配(曾经只认 open|closed 导致证据误丢)
        for line in ("22=open", "22=closed", "22=unknown"):
            self.assertIsNotNone(v6_exposure.RESPONSE_RE.fullmatch(line), line)
        self.assertIsNone(v6_exposure.RESPONSE_RE.fullmatch("22=flapping"))


if __name__ == "__main__":
    unittest.main()
