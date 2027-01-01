"""decision_dependency 的判据测试。

这一工具唯一的价值在于「不可伪造」。所以测试重点不是"能跑"，而是
**"不该算的绝不算"** —— 宁可零候选，不可产出假证据。
"""
from __future__ import annotations

import json
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest import mock

from tools import decision_dependency as dd


class CandidateCriteriaTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.alerts = self.dir / "alerts.json"
        self.audit = self.dir / "service-ctl-audit.jsonl"

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, alerts: dict, audit_rows: list[dict]):
        self.alerts.write_text(json.dumps(alerts, ensure_ascii=False), encoding="utf-8")
        self.audit.write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in audit_rows) + "\n",
            encoding="utf-8")
        return mock.patch.multiple(dd, ALERTS=self.alerts, CTL_AUDIT=self.audit)

    def test_resolved_with_related_action_is_candidate(self):
        """告警 resolved 且同期有**相关主机**的人工动作 ⇒ 候选。"""
        ts = 1_800_000_000.0
        with self._write(
            {"unit-mac-03/cpu": {"status": "resolved", "severity": "warn",
                                 "resolved_ts": ts, "count": 2, "msg": "cpu high"}},
            [{"ts": ts - 60, "action": "restart", "name": "unit-mac-03"}],
        ):
            got = dd.candidates()
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["alert_key"], "unit-mac-03/cpu")

    def test_unrelated_action_is_rejected(self):
        """★ 核心：不相干的人工动作**不得**算候选（实测踩过的假阳性）。"""
        ts = 1_800_000_000.0
        with self._write(
            {"infer-01/cpu": {"status": "resolved", "severity": "warn",
                              "resolved_ts": ts, "count": 1, "msg": "cpu"}},
            [{"ts": ts - 60, "action": "restart", "name": "omlx"}],  # 不是 infer-01
        ):
            got = dd.candidates()
        self.assertEqual(got, [], "不相干的动作不能算决策依赖")

    def test_still_firing_is_not_candidate(self):
        """还在 firing 的不算——没有人处理过它。"""
        ts = 1_800_000_000.0
        with self._write(
            {"h/x": {"status": "firing", "severity": "crit", "resolved_ts": ts}},
            [{"ts": ts, "action": "restart", "name": "h"}],
        ):
            self.assertEqual(dd.candidates(), [])

    def test_action_outside_window_is_rejected(self):
        """窗口外（>6h）的动作不算。"""
        ts = 1_800_000_000.0
        with self._write(
            {"h/x": {"status": "resolved", "severity": "warn", "resolved_ts": ts}},
            [{"ts": ts - 7 * 3600, "action": "restart", "name": "h"}],
        ):
            self.assertEqual(dd.candidates(), [])

    def test_manual_action_with_alert_is_candidate(self):
        """手工动作日志（log-action.py）关联到告警 ⇒ **必须**成为候选。

        这是最直接的决策依赖证据。要求两个字段：by（署名）+ alert（关联告警）。
        此测试断言候选**真的出现**且来源可辨识，不只是"返回了个 list"。
        """
        ts = 1_800_000_000.0
        (self.dir / "manual-actions.jsonl").write_text(json.dumps({
            "at": "2026-12-12T10:00:00Z", "ts": ts - 60, "by": "tester",
            "target": "h", "action": "killed runaway", "alert": "h/x", "note": "",
        }) + "\n", encoding="utf-8")
        self.alerts.write_text(json.dumps(
            {"h/x": {"status": "resolved", "severity": "warn", "resolved_ts": ts}}),
            encoding="utf-8")
        with mock.patch.multiple(dd, ALERTS=self.alerts,
                                 CTL_AUDIT=self.dir / "nonexistent.jsonl",
                                 STATE=self.dir):
            got = dd.candidates()
        self.assertEqual(len(got), 1, "手工动作关联告警后必须成为候选")
        self.assertEqual(got[0]["alert_key"], "h/x")
        self.assertEqual(got[0]["ctl_actions"][0]["from"], "manual-actions")

    def test_manual_action_without_alert_is_rejected(self):
        """**核心防伪**：未关联告警的手工动作不算决策依赖。"""
        ts = 1_800_000_000.0
        (self.dir / "manual-actions.jsonl").write_text(json.dumps({
            "at": "2026-12-12T10:00:00Z", "ts": ts - 60, "by": "tester",
            "target": "h", "action": "did something", "alert": "", "note": "",
        }) + "\n", encoding="utf-8")
        self.alerts.write_text(json.dumps(
            {"h/x": {"status": "resolved", "severity": "warn", "resolved_ts": ts}}),
            encoding="utf-8")
        with mock.patch.multiple(dd, ALERTS=self.alerts,
                                 CTL_AUDIT=self.dir / "nonexistent.jsonl",
                                 STATE=self.dir):
            got = dd.candidates()
        self.assertEqual(got, [], "没有 alert 字段的手工动作不能算因果证据")

    def test_no_audit_at_all_means_no_candidate(self):
        """看门狗自愈不写 service-ctl-audit ⇒ 零候选（机器自愈不是人的决定）。"""
        ts = 1_800_000_000.0
        with self._write(
            {"h/x": {"status": "resolved", "severity": "crit", "resolved_ts": ts}}, []):
            self.assertEqual(dd.candidates(), [])


if __name__ == "__main__":
    unittest.main()
