"""drift_check 的「问题消失 ⇒⇒ 发 resolve」集合到底从哪来(2026-12-11 修)。

⚠ 为什么要有这个文件(实测, 不是推断):
  中枢上两条 `fleet/drift-hub-crontab-undeclared` 在对应 finding 消失后**赖着不 resolved**
  ⇒⇒ 告警面只进不出(中枢那 1320 次 sent 里全是冷却重发, 不是新判定)。
  根因: 解除集合原先取自**上一版 drift.json 的 findings**, 而**不带 --notify 的只读跑
  也会覆写 drift.json** ⇒⇒ finding 在两次通知之间消失时, 它的键就被只读跑抹掉
  ⇒⇒ 下一轮 --notify 永远等不到它 ⇒⇒ **告警永远不消**。
  ⇒⇒ 与「判据错了就改判据」同一族: 这是判据取数口径的洞, 不是偶发。

契约(逐条钉住):
  ① 「已通知到告警面的 finding 集合」**单独持久化** ⇒⇒ 只读跑**不许把它缩小**。
  ② 解除集合 = (上一版 findings ∪ 已通知集合) − 这一版 findings ⇒⇒ 两个来源都取。
  ③ 只读跑**不动告警面**: 不 send、不 resolve。

用例 hermetic: 状态目录指向临时目录, tailscale / 清单 / cron / 巡检全部打桩
  ⇒⇒ 不碰真机, 不发真通知。
"""
import json
import sys
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import drift_check  # noqa: E402


def finding(key="k1", kind="demo", severity="warn"):
    return {"kind": kind, "key": key, "severity": severity, "msg": f"{kind}/{key}"}


class Harness:
    """把 run() 的外部依赖全部打桩, 只留下「findings 集合」这一个变量。"""

    def __init__(self, tmp: Path, findings: list[dict]):
        self.tmp = tmp
        self.findings = findings
        self.sent: list[tuple] = []
        self.resolved: list[tuple] = []
        # ⚠ patcher 必须**只创建一次**并在 finally 里 stop **同一批**
        #   ⇒⇒ 否则 started 的那些从未被停 ⇒⇒ 泄漏到后面的测试 ⇒⇒ 假失败。
        self._patchers = [
            patch.object(drift_check, "load_inventory", return_value=[]),
            patch.object(drift_check, "tailscale_json", return_value={"Peer": {}}),
            patch.object(drift_check, "compare", return_value=list(self.findings)),
            patch.object(drift_check, "generated_stale", return_value=False),
            patch.object(drift_check, "expiry_calendar_findings_from_disk", return_value=[]),
            patch.object(drift_check, "is_collector", return_value=False),
            patch.object(drift_check, "state_dir", return_value=self.tmp),
            patch.object(drift_check.notify, "send",
                        side_effect=lambda h, c, s, m: self.sent.append((h, c))),
            patch.object(drift_check.notify, "resolve",
                        side_effect=lambda h, c: self.resolved.append((h, c))),
        ]

    def run(self, notify_on: bool):
        for p in self._patchers:
            p.start()
        try:
            return drift_check.run(notify_on=notify_on)
        finally:
            for p in self._patchers:
                p.stop()


class AlertTransition(unittest.TestCase):
    def test_vanished_finding_is_resolved_even_after_a_read_only_run(self):
        """⚠ 核心回归: 只读跑夹在两次通知之间 ⇒⇒ 消失的 finding 照样要拿到 resolve。"""
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            h = Harness(tmp, [finding()])
            h.run(notify_on=True)
            self.assertEqual(h.sent, [("fleet", "drift-demo-k1")])
            self.assertEqual(h.resolved, [])

            # 只读跑: finding 消失了(finding 集合变空) —— 告警面不许被动
            h2 = Harness(tmp, [])
            h2.run(notify_on=False)
            self.assertEqual(h2.sent, [], "只读跑不许发告警")
            self.assertEqual(h2.resolved, [], "只读跑不许解除告警")

            # 下一轮通知: 那个消失的 finding 必须被解除
            h3 = Harness(tmp, [])
            h3.run(notify_on=True)
            self.assertIn(("fleet", "drift-demo-k1"), h3.resolved,
                          "消失的 finding 必须 resolve ⇒⇒ 否则告警永远赖着")

    def test_read_only_run_keeps_the_notified_set(self):
        """① 只读跑不许把「已通知集合」缩小。"""
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            Harness(tmp, [finding()]).run(notify_on=True)
            doc = json.loads((tmp / "drift.json").read_text())
            self.assertEqual(doc["notified"], [["demo", "k1"]])

            Harness(tmp, []).run(notify_on=False)
            doc = json.loads((tmp / "drift.json").read_text())
            self.assertEqual(doc["notified"], [["demo", "k1"]],
                             "只读跑把已通知集合抹掉 ⇒⇒ 下一轮就等不到 resolve ⇒⇒ 孤儿告警")

    def test_notify_run_rewrites_the_notified_set_to_the_current_findings(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            Harness(tmp, [finding("a"), finding("b", kind="demo2")]).run(notify_on=True)
            doc = json.loads((tmp / "drift.json").read_text())
            self.assertEqual(sorted(doc["notified"]), [["demo", "a"], ["demo2", "b"]])

            # 只剩 a 了 ⇒⇒ b 该被解除, 且已通知集合收缩到 a
            h = Harness(tmp, [finding("a")])
            h.run(notify_on=True)
            self.assertIn(("fleet", "drift-demo2-b"), h.resolved)
            doc = json.loads((tmp / "drift.json").read_text())
            self.assertEqual(doc["notified"], [["demo", "a"]])

    def test_no_previous_file_is_not_a_crash(self):
        """读不到上一版 drift.json ⇒⇒ 不许炸, 也不许凭空 resolve 一堆。"""
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            h = Harness(tmp, [finding()])
            h.run(notify_on=True)
            self.assertEqual(h.sent, [("fleet", "drift-demo-k1")])
            self.assertEqual(h.resolved, [])


if __name__ == "__main__":
    unittest.main()
