"""drift_check 重置哨兵 + schedule_check 对账器 的单元测试(2026-11-07 迭代: 护住新逻辑防回归)。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import drift_check  # noqa: E402
import schedule_check  # noqa: E402


class ResetSuspicionTests(unittest.TestCase):
    """KiwiVM 月重置哨兵: 临近日失联 → 触发; 其余静默。"""

    def setUp(self):
        self.hosts = [{"id": "bwg2", "reset_day": 23}, {"id": "plain", }]
        self.real_localtime = drift_check.time.localtime

    def tearDown(self):
        drift_check.time.localtime = self.real_localtime

    def _freeze(self, mday):
        drift_check.time.localtime = lambda *a: type("T", (), {"tm_mday": mday})()

    def test_near_reset_day_and_noaccess_fires(self):
        self._freeze(23)
        r = drift_check.reset_suspicion(self.hosts, {"hosts": {"bwg2": {"state": "noaccess"}}})
        self.assertIn("bwg2", r)
        self.assertIn("KiwiVM", r["bwg2"])

    def test_near_day_but_up_stays_silent(self):
        self._freeze(22)
        r = drift_check.reset_suspicion(self.hosts, {"hosts": {"bwg2": {"state": "up"}}})
        self.assertNotIn("bwg2", r)

    def test_far_day_down_stays_silent(self):
        self._freeze(7)
        r = drift_check.reset_suspicion(self.hosts, {"hosts": {"bwg2": {"state": "down"}}})
        self.assertNotIn("bwg2", r)

    def test_host_without_reset_day_never_fires(self):
        self._freeze(1)
        r = drift_check.reset_suspicion(self.hosts, {"hosts": {"plain": {"state": "down"}}})
        self.assertNotIn("plain", r)

    def test_month_boundary_window(self):
        # 跨月: 1 日临近上月末的 31 号重置日
        self._freeze(1)
        r = drift_check.reset_suspicion([{"id": "x", "reset_day": 31}],
                                        {"hosts": {"x": {"state": "down"}}})
        self.assertIn("x", r)


class ScheduleCheckTests(unittest.TestCase):
    """声明 vs plist 对账: 一致/缺失/漂移三态 + parse_kind 语法。"""

    @staticmethod
    def _loader(plists):
        return lambda p: plists.get(p.name)

    def test_parse_kind_three_syntaxes(self):
        self.assertEqual(schedule_check.parse_kind("interval:300"), {"StartInterval": 300})
        self.assertEqual(schedule_check.parse_kind("daily:8:00"),
                         {"StartCalendarInterval": {"Hour": 8, "Minute": 0}})
        self.assertEqual(schedule_check.parse_kind("minutes:0,30"),
                         {"StartCalendarInterval": [{"Minute": 0}, {"Minute": 30}]})

    def test_matching_plist_no_findings(self):
        jobs = [{"host": "me", "name": "cycle", "kind": "interval:300", "cmd": "sh tools/cycle.sh"}]
        plists = {"com.fleetops.cycle.plist": {"StartInterval": 300,
                                               "ProgramArguments": ["/bin/sh", "tools/cycle.sh"]}}
        self.assertEqual(schedule_check.check_host(jobs, "me", plist_loader=self._loader(plists)), [])

    def test_missing_plist_reported(self):
        jobs = [{"host": "me", "name": "cycle", "kind": "interval:300", "cmd": "sh tools/cycle.sh"}]
        findings = schedule_check.check_host(jobs, "me", plist_loader=self._loader({}))
        self.assertEqual(findings[0]["kind"], "schedule-missing")

    def test_drift_reported(self):
        jobs = [{"host": "me", "name": "cycle", "kind": "interval:300", "cmd": "sh tools/cycle.sh"}]
        plists = {"com.fleetops.cycle.plist": {"StartCalendarInterval": {"Hour": 3},  # 声明 interval 实际 calendar
                                               "ProgramArguments": ["/bin/sh", "tools/cycle.sh"]}}
        findings = schedule_check.check_host(jobs, "me", plist_loader=self._loader(plists))
        self.assertEqual(findings[0]["kind"], "schedule-drift")

    def test_other_hosts_jobs_ignored(self):
        jobs = [{"host": "other", "name": "cycle", "kind": "interval:300", "cmd": "sh tools/cycle.sh"}]
        self.assertEqual(schedule_check.check_host(jobs, "me", plist_loader=self._loader({})), [])


if __name__ == "__main__":
    unittest.main()
