"""drift_check 重置哨兵 + schedule_check 对账器 的单元测试(2026-11-07 迭代: 护住新逻辑防回归)。"""
import subprocess
import sys
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest import mock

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

    def test_expected_offline_host_is_info_not_warn(self):
        self._freeze(1)
        hosts = [{"id": "bwg3", "reset_day": 2, "expected_offline": True},
                 {"id": "bwg2", "reset_day": 2}]
        findings = drift_check.reset_suspect_findings(
            hosts, {"hosts": {"bwg3": {"state": "down"}, "bwg2": {"state": "down"}}})
        by_key = {f["key"]: f for f in findings}
        self.assertEqual(by_key["bwg3"]["severity"], "info")
        self.assertEqual(by_key["bwg2"]["severity"], "warn")


class ScheduleCheckTests(unittest.TestCase):
    """声明 vs plist 对账: 一致/缺失/漂移三态 + parse_kind 语法。"""

    def setUp(self):
        # 本机 crontab 里可能有 cycle.sh。用户域用例必须看到空 crontab，否则结果随宿主变。
        self._crontab = mock.patch.object(schedule_check, "read_user_crontab", return_value="")
        self._crontab.start()

    def tearDown(self):
        self._crontab.stop()

    @staticmethod
    def _loader(plists):
        return lambda p: plists.get(p.name)

    @staticmethod
    def _cycle_job():
        return {"host": "me", "name": "cycle", "domain": "user",
                "kind": "interval:300", "cmd": "sh tools/cycle.sh"}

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

    def test_disabled_agent_without_crontab_is_disabled_not_drift(self):
        plists = {"com.fleetops.cycle.plist": {
            "Disabled": True,
            "StartInterval": 999,
            "ProgramArguments": ["/bin/sh", "tools/cycle.sh"],
        }}
        findings = schedule_check.check_host(
            [self._cycle_job()], "me", plist_loader=self._loader(plists),
            crontab_reader=lambda: "# leftover tools/cycle.sh\n",
        )
        self.assertEqual([item["kind"] for item in findings], ["schedule-disabled"])

    def test_disabled_agent_with_crontab_line_has_no_findings(self):
        plists = {"com.fleetops.cycle.plist": {
            "Disabled": True,
            "StartInterval": 300,
            "ProgramArguments": ["/bin/sh", "tools/cycle.sh"],
        }}
        findings = schedule_check.check_host(
            [self._cycle_job()], "me", plist_loader=self._loader(plists),
            crontab_reader=lambda: "*/5 * * * * /bin/sh /repo/tools/cycle.sh\n",
        )
        self.assertEqual(findings, [])

    def test_missing_plist_with_crontab_line_has_no_findings(self):
        findings = schedule_check.check_host(
            [self._cycle_job()], "me", plist_loader=self._loader({}),
            crontab_reader=lambda: "0 8 * * * uv run --script tools/daily_report.py\n"
                                   "*/5 * * * * /bin/sh tools/cycle.sh\n",
        )
        self.assertEqual(findings, [])

    def test_cycle_crontab_does_not_cover_an_unrelated_user_job(self):
        job = {"host": "me", "name": "logrotate", "domain": "user",
               "kind": "daily:3:40", "cmd": "run --script tools/rotate_logs.py"}
        findings = schedule_check.check_host(
            [job], "me", plist_loader=self._loader({}),
            crontab_reader=lambda: "*/5 * * * * /bin/sh tools/cycle.sh\n",
        )
        self.assertEqual([item["kind"] for item in findings], ["schedule-missing"])


class SystemScheduleCheckTests(unittest.TestCase):
    agent_dir = Path("/test/LaunchAgents")
    daemon_dir = Path("/test/LaunchDaemons")
    job = {
        "host": "me",
        "name": "magpie-audit",
        "kind": "daily:3:50",
        "cmd": "run --script tools/magpie_audit.py --notify",
        "domain": "system",
    }
    label = "com.fleetops.magpie-audit"

    def plist(self, *, label=None, script="magpie_audit.py"):
        return {
            "Label": label or self.label,
            "StartCalendarInterval": {"Hour": 3, "Minute": 50},
            "ProgramArguments": ["/usr/bin/uv", "run", "--script", f"/repo/tools/{script}", "--notify"],
        }


    def test_existing_system_plist_is_not_a_missing_launch_agent(self):
        path = Path("/Library/LaunchDaemons") / (self.label + ".plist")
        with mock.patch.object(schedule_check, "system_job_finding", return_value=(None, True), create=True):
            findings = schedule_check.check_host(
                [self.job], "me", agent_dir=self.agent_dir, plist_loader={path: self.plist()}.get,
            )
        self.assertEqual(findings, [])

    def test_matching_daemon_uses_system_path_and_checks_registration(self):
        path = self.daemon_dir / (self.label + ".plist")
        loader = mock.Mock(side_effect={path: self.plist()}.get)
        runtime = mock.Mock(return_value=(None, True))
        findings = schedule_check.check_host(
            [self.job], "me", agent_dir=self.agent_dir, daemon_dir=self.daemon_dir,
            plist_loader=loader, runtime_checker=runtime,
        )
        self.assertEqual(findings, [])
        loader.assert_called_once_with(path)
        runtime.assert_called_once_with(self.label, path)

    def test_wrong_script_basename_or_label_is_drift(self):
        for plist in [self.plist(script="ignore-magpie_audit.py"), self.plist(label="other.label")]:
            with self.subTest(plist=plist):
                findings = schedule_check.check_host(
                    [self.job], "me", plist_loader=lambda _path: plist,
                    runtime_checker=lambda *_args: (None, True),
                )
                self.assertEqual([item["kind"] for item in findings], ["schedule-drift"])


    def test_system_job_requires_exact_script_suffix_and_ordered_arguments(self):
        job = dict(self.job, cmd=self.job["cmd"] + " --label sample")
        correct = ["/usr/bin/uv", "run", "--script", "/repo/tools/magpie_audit.py", "--notify", "--label", "sample"]
        self.assertEqual(schedule_check.check_host(
            [job], "me", plist_loader=lambda _path: dict(self.plist(), ProgramArguments=correct),
            runtime_checker=lambda *_args: (None, True),
        ), [])
        for args in [
            [*correct[:3], "/repo/other/magpie_audit.py", *correct[4:]],
            [*correct[:4], "--label", "sample", "--notify"],
            [*correct, "--unexpected"],
            [*correct[:3], "/repo/tools/other.py", *correct[3:]],
        ]:
            with self.subTest(args=args):
                plist = dict(self.plist(), ProgramArguments=args)
                findings = schedule_check.check_host(
                    [job], "me", plist_loader=lambda _path: plist,
                    runtime_checker=mock.Mock(return_value=(None, True)),
                )
                self.assertEqual([item["kind"] for item in findings], ["schedule-drift"])


    def test_system_plist_without_label_cannot_pass_using_old_registration(self):
        plist = self.plist()
        del plist["Label"]
        runtime = mock.Mock(return_value=(None, True))
        findings = schedule_check.check_host(
            [self.job], "me", plist_loader=lambda _path: plist, runtime_checker=runtime,
        )
        self.assertEqual([item["kind"] for item in findings], ["schedule-drift"])
        runtime.assert_not_called()

    def test_unreadable_plist_is_distinct_from_missing(self):
        findings = schedule_check.check_host(
            [self.job], "me", plist_loader=mock.Mock(side_effect=PermissionError),
        )
        self.assertEqual([item["kind"] for item in findings], ["schedule-unreadable"])

    def test_system_runtime_states(self):
        target = f"system/{self.label}"
        path = self.daemon_dir / (self.label + ".plist")
        prefix = f"{target} = {{\n\tpath = {path}\n"
        cases = [
            (0, f"{prefix}\tstate = running\n\truns = 1\n", "", None),
            (0, f"{prefix}\tstate = not running\n\truns = 0\n", "", None),
            (0, f"{prefix}\tstate = not running\n\truns = 2\n\tlast exit code = 0\n", "", None),
            (0, f"{prefix}\tstate = not running\n\truns = 2\n\tlast exit code = 9\n", "", "schedule-exit"),
            (0, f"{prefix}\tstate = not running\n\truns = 2\n", "", "schedule-unreadable"),
            (0, f"{target} = {{\n\tpath = /other.plist\n\tlast exit code = 0\n", "", "schedule-drift"),
            (113, "", f'Could not find service "{self.label}" in domain for system', "schedule-unregistered"),
            (1, "", "Permission denied", "schedule-unreadable"),
        ]
        for rc, stdout, stderr, kind in cases:
            with self.subTest(rc=rc, stdout=stdout, stderr=stderr):
                runner = mock.Mock(return_value=subprocess.CompletedProcess([], rc, stdout, stderr))
                finding, successful_exit = schedule_check.system_job_finding(self.label, path, runner=runner)
                self.assertEqual(finding and finding["kind"], kind)
                self.assertEqual(successful_exit, kind is None and "\tlast exit code = 0\n" in stdout)
                args, kwargs = runner.call_args
                self.assertEqual(args[0], ["/bin/launchctl", "print", target])
                self.assertGreater(kwargs["timeout"], 0)
                self.assertLessEqual(kwargs["timeout"], 5)

    def test_runtime_timeout_is_unreadable(self):
        runner = mock.Mock(side_effect=subprocess.TimeoutExpired("/bin/launchctl", 3))
        finding, successful_exit = schedule_check.system_job_finding(
            self.label, self.daemon_dir / (self.label + ".plist"), runner=runner
        )
        self.assertEqual(finding["kind"], "schedule-unreadable")
        self.assertFalse(successful_exit)

    def test_notify_recovers_only_fully_checked_local_job(self):
        jobs = [
            self.job,
            dict(self.job, name="drifted"),
            dict(self.job, name="other-job", host="other"),
        ]
        with (
            mock.patch.object(sys, "argv", ["schedule_check.py", "--notify", "--json"]),
            mock.patch.object(schedule_check, "load_toml", return_value={"job": jobs}),
            mock.patch.object(schedule_check, "local_host_id", return_value="me"),
            mock.patch.object(schedule_check, "load_plist", side_effect=[
                self.plist(), self.plist(label="other.label"),
            ]),
            mock.patch.object(schedule_check, "system_job_finding", return_value=(None, True)),
            mock.patch.object(schedule_check.notify, "resolve") as resolve,
            mock.patch.object(schedule_check.notify, "send") as send,
            mock.patch("builtins.print"),
        ):
            self.assertEqual(schedule_check.main(), 1)
        recover_keys = [call.args[1] for call in resolve.call_args_list]
        self.assertIn("schedule-schedule-missing-magpie-audit", recover_keys)
        self.assertEqual(len(set(recover_keys)), len(recover_keys))
        self.assertTrue(all(key.endswith("-magpie-audit") for key in recover_keys))
        send.assert_called_once()
        self.assertEqual(send.call_args.args[1], "schedule-schedule-drift-drifted")


    def test_exit_failure_recovers_only_after_explicit_success(self):
        path = Path("/Library/LaunchDaemons") / (self.label + ".plist")
        missing_key = "schedule-schedule-missing-magpie-audit"
        exit_key = "schedule-schedule-exit-magpie-audit"
        prefix = f"system/{self.label} = {{\n\tpath = {path}\n"
        cases = [
            ("\tstate = running\n\truns = 1\n", False),
            ("\tstate = not running\n\truns = 0\n", False),
            ("\tstate = not running\n\truns = 1\n\tlast exit code = 0\n", True),
        ]
        for fields, has_success in cases:
            with (
                self.subTest(fields=fields),
                mock.patch.object(sys, "argv", ["schedule_check.py", "--notify", "--json"]),
                mock.patch.object(schedule_check, "load_toml", return_value={"job": [self.job]}),
                mock.patch.object(schedule_check, "local_host_id", return_value="me"),
                mock.patch.object(schedule_check, "load_plist", return_value=self.plist()),
                mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, prefix + fields, "")),
                mock.patch.object(schedule_check.notify, "resolve") as resolve,
                mock.patch.object(schedule_check.notify, "send") as send,
                mock.patch("builtins.print"),
            ):
                self.assertEqual(schedule_check.main(), 0)
                recovery = [call.args[1] for call in resolve.call_args_list]
                self.assertIn(missing_key, recovery)
                self.assertNotIn("schedule-schedule-drift-magpie-audit", recovery)
                self.assertEqual(exit_key in recovery, has_success)
                send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
