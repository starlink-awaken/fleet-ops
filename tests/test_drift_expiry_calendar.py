"""drift_check 的 expiry-calendar 投影对账(2026-12-09): 到期真源 ↔ 人读日历。

背景: docs/OPERATIONS-CALENDAR.md 是 config/expiry.toml 的手抄投影, 曾经脱节 ——
真源里域名注册(2033-12-28)与实例到期(2027-09-22)早已补全, 日历却仍写 UNKNOWN;
tencent-light 到期日改了, 日历那一行也不会自己跟着改 ⇒ ⇒ 提醒机制本身在腐。
这些用例把"日历必须是真源的投影"这条契约钉死。
"""
import sys
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import drift_check  # noqa: E402


CALENDAR_OK = """# 运维到期日历（人读投影）

## 周期事件

| 时点 | 事项 | 动作 |
|---|---|---|
| 每月 2 日 | bwg3 KiwiVM 月重置 | 动作三 |
| 每月 23 日 | bwg2 KiwiVM 月重置 | 动作二 |

## 一次性到期

| 日期 | 事项 | 动作 | 日报预警 |
|---|---|---|---|
| 2027-12-15 | tencent-light-01 轻量机到期 | 动作一 | 提前 14 天 |

## 待补全（W0 审计项）

| 事项 | 现状 |
|---|---|
| github token 存放位置 | UNKNOWN——凭据盘点项 |
"""


def _events():
    return [
        {"id": "bwg2-monthly-reset", "type": "monthly", "day": 23, "title": "bwg2 KiwiVM 月重置"},
        {"id": "bwg3-monthly-reset", "type": "monthly", "day": 2, "title": "bwg3 KiwiVM 月重置"},
        {"id": "tencent-light-expiry", "type": "date", "date": "2027-12-15",
         "title": "tencent-light-01 轻量机到期"},
        {"id": "derp-le-certs", "type": "note", "title": "LE 证书 acme.sh 自动续"},
        {"id": "unknown-one", "type": "date", "date": "UNKNOWN", "title": "待补全的一项"},
    ]


class ParseCalendarRowsTests(unittest.TestCase):
    """只认「一次性到期」「周期事件」两张表; 其它小节的表不进比对。"""

    def test_parses_both_tables(self):
        one, monthly = drift_check.parse_calendar_rows(CALENDAR_OK)
        self.assertEqual(one, [{"date": "2027-12-15", "title": "tencent-light-01 轻量机到期"}])
        self.assertEqual(monthly, [
            {"day": 2, "title": "bwg3 KiwiVM 月重置"},
            {"day": 23, "title": "bwg2 KiwiVM 月重置"},
        ])

    def test_other_sections_are_ignored(self):
        text = CALENDAR_OK + "\n## 其它表\n\n| 日期 | 事项 |\n|---|---|\n| 2026-01-01 | 不该被算进来 |\n"
        one, monthly = drift_check.parse_calendar_rows(text)
        self.assertEqual([r["date"] for r in one], ["2027-12-15"])
        self.assertEqual(len(monthly), 2)

    def test_empty_document_is_not_an_error(self):
        self.assertEqual(drift_check.parse_calendar_rows(""), ([], []))


class ExpiryCalendarFindingsTests(unittest.TestCase):
    """双向比对: 真源→日历 与 日历→真源, 缺一方向都会漏。"""

    def test_consistent_calendar_has_no_findings(self):
        self.assertEqual(drift_check.expiry_calendar_findings(_events(), CALENDAR_OK), [])

    def test_missing_calendar_row_is_found(self):
        events = _events() + [{"id": "domain-fshwjw", "type": "date", "date": "2033-12-28",
                               "title": "fshwjw.top 域名注册到期"}]
        fs = drift_check.expiry_calendar_findings(events, CALENDAR_OK)
        self.assertEqual(len(fs), 1)
        self.assertEqual(fs[0]["key"], "domain-fshwjw")
        self.assertIn("没有这一行", fs[0]["msg"])

    def test_stale_calendar_date_is_found(self):
        events = [dict(e, date="2026-12-15") if e.get("id") == "tencent-light-expiry" else e
                  for e in _events()]
        fs = drift_check.expiry_calendar_findings(events, CALENDAR_OK)
        keys = {f["key"] for f in fs}
        self.assertIn("tencent-light-expiry", keys)   # 日历那一行是旧日期
        self.assertIn("calendar-2027-12-15", keys)    # 日历多出来的旧行

    def test_title_mismatch_is_found(self):
        text = CALENDAR_OK.replace("tencent-light-01 轻量机到期", "tencent-light-01 轻量机过期")
        fs = drift_check.expiry_calendar_findings(_events(), text)
        self.assertEqual(len(fs), 1)
        self.assertIn("标题与日历不一致", fs[0]["msg"])

    def test_calendar_extra_row_is_found(self):
        text = CALENDAR_OK.replace(
            "| 2027-12-15 | tencent-light-01 轻量机到期 | 动作一 | 提前 14 天 |",
            "| 2027-12-15 | tencent-light-01 轻量机到期 | 动作一 | 提前 14 天 |\n"
            "| 2026-12-15 | 已经过期的旧行 | 旧动作 | 无 |")
        fs = drift_check.expiry_calendar_findings(_events(), text)
        self.assertEqual([f["key"] for f in fs], ["calendar-2026-12-15"])

    def test_missing_monthly_row_is_found(self):
        events = _events() + [{"id": "bwg4-monthly-reset", "type": "monthly", "day": 9,
                               "title": "bwg4 KiwiVM 月重置"}]
        fs = drift_check.expiry_calendar_findings(events, CALENDAR_OK)
        self.assertEqual([f["key"] for f in fs], ["bwg4-monthly-reset"])

    def test_note_and_unknown_need_no_calendar_row(self):
        # _events() 里的 derp-le-certs(note) 与 unknown-one(date=UNKNOWN) 都没有日历行, 仍应零发现
        self.assertEqual(drift_check.expiry_calendar_findings(_events(), CALENDAR_OK), [])

    def test_malformed_event_is_skipped_not_crashed(self):
        events = _events() + [None, "not-a-dict", {"id": "x", "type": "monthly", "day": "13"},
                              {"id": "y", "type": "monthly", "day": True}]
        self.assertEqual(drift_check.expiry_calendar_findings(events, CALENDAR_OK), [])


class ExpiryCalendarFromDiskTests(unittest.TestCase):
    """读不到 ⇒ 报"读不到", 不报"一致"(读不到 ≠ 没有)。"""

    def test_unreadable_source_fails_closed(self):
        with mock.patch.object(drift_check, "EXPIRY_CONFIG", Path("/nonexistent/expiry.toml")):
            fs = drift_check.expiry_calendar_findings_from_disk()
        self.assertEqual(len(fs), 1)
        self.assertEqual(fs[0]["severity"], "crit")
        self.assertIn("读不到", fs[0]["msg"])

    def test_unreadable_calendar_fails_closed(self):
        with mock.patch.object(drift_check, "CALENDAR_DOC", Path("/nonexistent/calendar.md")):
            fs = drift_check.expiry_calendar_findings_from_disk()
        self.assertEqual(len(fs), 1)
        self.assertEqual(fs[0]["severity"], "crit")
        self.assertIn("读不到", fs[0]["msg"])


class RepoProjectionTests(unittest.TestCase):
    """仓内实况: 真源与日历必须一致 —— 这条用例就是那道 lint 本身。"""

    def test_repo_expiry_and_calendar_agree(self):
        fs = drift_check.expiry_calendar_findings_from_disk()
        self.assertEqual(fs, [], f"到期真源与日历投影漂移: {fs}")


if __name__ == "__main__":
    unittest.main()
