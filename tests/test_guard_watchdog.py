"""Tests for tools/fleet-guard-watchdog.sh semantic round & stale-verification monitoring."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "tools" / "fleet-guard-watchdog.sh"

FAKE_LAUNCHCTL = r"""#!/usr/bin/env python3
import json, os, sys, datetime
def now_iso():
    import time as _t
    return datetime.datetime.fromtimestamp(_t.time() + 60, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
args = sys.argv[1:]
with open(os.environ["FAKE_LC_CALLS"], "a") as f:
    f.write(json.dumps(args) + "\n")
if args and args[0] == "list":
    print('123\t0\tsh.brew.grafana')
    sys.exit(0)
if args and args[0] == "kickstart":
    label = args[-1].split("/")[-1]
    m = json.load(open(os.environ["FAKE_KICK_MAP"]))
    target = m.get(label)
    if target:
        now = now_iso()
        with open(target, "a") as fh:
            fh.write(json.dumps({"ts": now, "node": "node-a", "status": "up"}) + "\n")
            fh.write(json.dumps({"ts": now, "node": "_summary", "status": "up=1/down=0", "checked": 1}) + "\n")
    sys.exit(0)
sys.exit(0)
"""

FAKE_SLEEP = "#!/bin/sh\nexit 0\n"

FAKE_CURL = r"""#!/bin/sh
[ -n "$FAKE_CURL_LOG" ] && printf '%s\n' "$*" >> "$FAKE_CURL_LOG"
if [ -n "${FAKE_CURL_RC:-}" ]; then exit "$FAKE_CURL_RC"; fi
printf '%s' "${FAKE_HTTP_CODE:-200}"
exit 0
"""


def iso_now(offset_s: int = 0) -> str:
    return datetime.fromtimestamp(time.time() + offset_s, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def healthy_round(ts: str | None = None) -> str:
    ts = ts or iso_now()
    return (
        json.dumps({"ts": ts, "node": "node-a", "status": "up"}) + "\n"
        + json.dumps({"ts": ts, "node": "_summary", "status": "up=1/down=0", "checked": 1}) + "\n"
    )



def default_receipt_for(rel: str) -> str:
    now = iso_now()
    if rel.endswith(("offsite-verify.jsonl", "backup-verify.jsonl")):
        return json.dumps({"ts": now, "item": "summary", "status": "ok", "detail": "healthy"}) + "\n"
    if rel.endswith("grafana-backup/backup.jsonl"):
        return json.dumps({"ts": now, "db_bytes": 2166784, "ds_rows": 2, "config_bytes": 122955}) + "\n"
    if rel.endswith("prometheus-backup/backup.jsonl"):
        return json.dumps({"ts": now, "bytes": 562776908, "verify": "ok"}) + "\n"
    if rel.endswith("lxc-obs-nas-backup.jsonl"):
        return json.dumps({"ts": now, "status": "ok", "ok": True}) + "\n"
    return healthy_round(now)

class GuardWatchdogTests(unittest.TestCase):
    def run_gw(self, files: dict[str, str], extra_args=None, kick_map=None, state_init: str = "",
               pre_lock_age=None, explicit_paths=True, launchctl_body=None, extra_env=None):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            bin_dir = t / "bin"
            bin_dir.mkdir()
            lc = bin_dir / "fake-launchctl"
            lc.write_text(launchctl_body if launchctl_body is not None else FAKE_LAUNCHCTL)
            lc.chmod(0o755)
            sl = bin_dir / "sleep"
            sl.write_text(FAKE_SLEEP)
            sl.chmod(0o755)
            cu = bin_dir / "curl"
            cu.write_text(FAKE_CURL)
            cu.chmod(0o755)

            fmap = {}
            for name, content in files.items():
                if "/" in name:
                    continue
                fp = t / f"{name}.jsonl"
                fp.write_text(content)
                fmap[name] = str(fp)
            # map all home-relative default paths by overriding HOME to temp HOME with matching subpaths
            home = t / "home"
            for rel in [
                ".local/state/fleet-ops/net-heal.jsonl",
                ".local/state/fleet-ops/task-audit.jsonl",
                ".local/state/fleet-ops/tailscale-guard.jsonl",
                ".local/state/fleet-ops/backup-verify.jsonl",
                ".local/state/fleet-ops/offsite-verify.jsonl",
                ".local/state/fleet-ops/i9-forensics-health.jsonl",
                ".local/state/fleet-ops/monitoring-scripts-drift.jsonl",
                ".local/state/fleet-ops/lxc-obs-nas-backup.jsonl",
                ".local/state/grafana-backup/backup.jsonl",
                ".local/state/prometheus-backup/backup.jsonl",
                ".local/state/fleet-ops/lxc-obs-nas-restore-drill.jsonl",
            ]:
                p = home / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                key = rel.split("/")[-1].replace(".jsonl", "")
                content = files.get(rel) or files.get(key) or default_receipt_for(rel)
                p.write_text(content)
            lock_dir = home / ".local/state/fleet-ops/guard-watchdog.lock.d"
            if pre_lock_age is not None:
                lock_dir.mkdir(parents=True, exist_ok=True)
                ts_lock = time.time() - pre_lock_age
                os.utime(lock_dir, (ts_lock, ts_lock))
            lc_calls = t / "lc_calls.jsonl"
            km = t / "kick_map.json"
            km.write_text(json.dumps(kick_map if kick_map is not None else {
                "com.local.fleet-tailscale-guard": str(home / ".local/state/fleet-ops/tailscale-guard.jsonl"),
            }))
            if state_init:
                (t / "gw.state").write_text(state_init)
            env = dict(os.environ)
            env.update({
                "HOME": str(home),
                "PATH": f"{bin_dir}:{env['PATH']}",
                "GW_LAUNCHCTL_BIN": str(lc),
                "GW_LOG": str(t / "gw.jsonl"),
                "GW_STATE": str(t / "gw.state"),
                "FAKE_LC_CALLS": str(lc_calls),
                "FAKE_KICK_MAP": str(km),
                "FAKE_CURL_LOG": str(t / "curl_calls.txt"),
            })
            if not explicit_paths:
                env.pop("GW_LOG", None)
                env.pop("GW_STATE", None)
            if extra_env:
                env.update(extra_env)
            r = subprocess.run(["/bin/bash", str(SCRIPT)] + (extra_args or []),
                               env=env, capture_output=True, text=True, timeout=45)
            self.assertEqual(r.returncode, 0, msg=r.stderr)
            logs = [json.loads(l) for l in (t / "gw.jsonl").read_text().splitlines()] if (t / "gw.jsonl").exists() else []
            calls = [json.loads(l) for l in lc_calls.read_text().splitlines()] if lc_calls.exists() else []
            curl_calls = (t / "curl_calls.txt").read_text().splitlines() if (t / "curl_calls.txt").exists() else []
            self._last_home = home
            self._lock_exists_after_run = lock_dir.exists()
            return logs, calls, curl_calls

    def test_all_healthy_ok_and_no_kickstart(self):
        logs, calls, _ = self.run_gw({})
        statuses = {l.get("node"): l.get("status") for l in logs if l.get("node")}
        self.assertEqual(statuses.get("net-heal"), "ok", msg=str(logs))
        self.assertEqual(statuses.get("ts-guard"), "ok")
        self.assertEqual(statuses.get("backup-verify"), "ok")
        self.assertEqual(statuses.get("offsite-verify"), "ok")
        for key in ("i9-forensics-health", "scripts-drift", "lxc-nas-backup", "tsdb-backup", "lxc-nas-restore-drill"):
            self.assertEqual(statuses.get(key), "ok", msg=str(logs))
        self.assertFalse(any(a[0] == "kickstart" for a in calls), msg=str(calls))
        summary = [l for l in logs if l.get("node") == "_summary"][0]
        self.assertEqual(summary["checked"], 13)

    def test_discover_empty_round_is_detected_and_recovers(self):
        ts = iso_now()
        empty_round = (
            json.dumps({"ts": ts, "node": "_guard", "status": "discover_empty", "action": "skip_round"}) + "\n"
        )
        logs, calls, _ = self.run_gw({"tailscale-guard": empty_round})
        tg = [l for l in logs if l.get("node") == "ts-guard"][0]
        self.assertEqual(tg["status"], "recovered", msg=str(tg))
        self.assertTrue(any(a[0] == "kickstart" and "com.local.fleet-tailscale-guard" in a[-1] for a in calls))

    def test_dry_run_stale_backup_verify_would_recover_without_kickstart(self):
        stale = json.dumps({"ts": iso_now(-50 * 3600), "item": "summary", "status": "ok"}) + "\n"
        logs, calls, _ = self.run_gw({"backup-verify": stale}, extra_args=["--dry-run"])
        bv = [l for l in logs if l.get("node") == "backup-verify"][0]
        self.assertEqual(bv["status"], "would_recover", msg=str(bv))
        self.assertTrue(bv.get("dry_run"))
        self.assertFalse(any(a[0] == "kickstart" for a in calls), msg=str(calls))

    def test_checked_at_receipt_fresh_is_ok(self):
        logs, _, _ = self.run_gw({
            "i9-forensics-health": json.dumps({"checked_at": iso_now(), "ok": True}) + "\n",
        })
        row = [l for l in logs if l.get("node") == "i9-forensics-health"][0]
        self.assertEqual(row["status"], "ok", msg=str(row))
        self.assertLessEqual(row["age_sec"], 30)

    def test_cron_receipt_stale_then_alerts_without_kickstart(self):
        stale = json.dumps({"checked_at": iso_now(-7200), "ok": True}) + "\n"
        logs, calls, _ = self.run_gw({"i9-forensics-health": stale})
        row = [l for l in logs if l.get("node") == "i9-forensics-health"][0]
        self.assertEqual(row["status"], "stale", msg=str(row))
        self.assertEqual(row["fails"], 1)
        self.assertFalse(any(a[0] == "kickstart" for a in calls), msg=str(calls))

        logs2, calls2, curl2 = self.run_gw({"i9-forensics-health": stale},
                                           state_init="i9-forensics-health=1\n")
        row2 = [l for l in logs2 if l.get("node") == "i9-forensics-health"][0]
        self.assertEqual(row2["status"], "alerting", msg=str(row2))
        self.assertFalse(any(a[0] == "kickstart" for a in calls2), msg=str(calls2))
        self.assertTrue(any("GuardWatchdogStale" in c for c in curl2), msg=str(curl2))

    def test_fresh_but_ok_false_cron_receipt_is_sem_failure_and_debounces(self):
        bad = json.dumps({"ts": iso_now(), "ok": False}) + "\n"
        logs, calls, _ = self.run_gw({"lxc-obs-nas-restore-drill": bad})
        row = [l for l in logs if l.get("node") == "lxc-nas-restore-drill"][0]
        self.assertEqual(row["status"], "stale", msg=str(row))
        self.assertEqual(row["sem_ok"], 0, msg=str(row))
        self.assertEqual(row["fails"], 1)
        self.assertFalse(any(a[0] == "kickstart" for a in calls))

        logs2, _, curl2 = self.run_gw({"lxc-obs-nas-restore-drill": bad},
                                      state_init="lxc-nas-restore-drill=1\n")
        row2 = [l for l in logs2 if l.get("node") == "lxc-nas-restore-drill"][0]
        self.assertEqual(row2["status"], "alerting", msg=str(row2))
        self.assertEqual(row2["sem_ok"], 0)
        self.assertTrue(any("GuardWatchdogStale" in c for c in curl2))

    def test_send_alert_throttle_only_counts_successful_delivery_and_scoped_per_name(self):
        with tempfile.TemporaryDirectory() as td:
            cd_path = str(Path(td) / "cooldown.json")
            failing_a = json.dumps({"ts": iso_now(), "ok": False, "status": "failed"}) + "\n"
            # round 1: sends once
            logs1, _, calls1 = self.run_gw(
                {"lxc-obs-nas-backup": failing_a}, state_init="lxc-nas-backup=5\n",
                extra_env={"GW_NOTIFY_COOLDOWN_FILE": cd_path})
            self.assertTrue(any(l.get("alert") == "sent" for l in logs1), msg=str(logs1))
            self.assertTrue(len(calls1) >= 1)

            # round 2 within cooldown: skipped without HTTP call and without send failure
            logs2, _, calls2 = self.run_gw(
                {"lxc-obs-nas-backup": failing_a}, state_init="lxc-nas-backup=5\n",
                extra_env={"GW_NOTIFY_COOLDOWN_FILE": cd_path})
            self.assertTrue(any(l.get("alert") == "cooldown_skip" for l in logs2), msg=str(logs2))
            self.assertEqual(calls2, [], "cooldown 内不得再次发起 HTTP 告警请求")
            self.assertEqual([l for l in logs2 if l.get("node") == "_summary"][-1].get("send_alert_failed"), 0)

            # round 3 with cooldown=0: sends again (throttle expires)
            logs3, _, calls3 = self.run_gw(
                {"lxc-obs-nas-backup": failing_a}, state_init="lxc-nas-backup=5\n",
                extra_env={"GW_NOTIFY_COOLDOWN_FILE": cd_path, "GW_NOTIFY_COOLDOWN_SEC": "0"})
            self.assertTrue(any(l.get("alert") == "sent" for l in logs3), msg=str(logs3))
            self.assertTrue(len(calls3) >= 1)

    def test_failed_delivery_does_not_set_cooldown_and_other_names_unaffected(self):
        with tempfile.TemporaryDirectory() as td:
            cd_path = str(Path(td) / "cooldown.json")
            fail_a = json.dumps({"ts": iso_now(), "ok": False, "status": "failed"}) + "\n"
            # first delivery fails 404 -> must NOT write cooldown
            logs_fail, _, _ = self.run_gw(
                {"lxc-obs-nas-backup": fail_a}, state_init="lxc-nas-backup=5\n",
                extra_env={"GW_NOTIFY_COOLDOWN_FILE": cd_path, "FAKE_HTTP_CODE": "404"})
            self.assertTrue(any(l.get("alert") == "failed" for l in logs_fail))
            # immediate retry must attempt and succeed (not blocked by failed attempt)
            logs_ok, _, calls_ok = self.run_gw(
                {"lxc-obs-nas-backup": fail_a}, state_init="lxc-nas-backup=5\n",
                extra_env={"GW_NOTIFY_COOLDOWN_FILE": cd_path})
            self.assertTrue(any(l.get("alert") == "sent" for l in logs_ok), msg=str(logs_ok))
            self.assertTrue(len(calls_ok) >= 1)

            # a DIFFERENT failing name must still alert immediately despite A in cooldown
            fail_b = json.dumps({"ts": iso_now(), "ok": False, "status": "failed"}) + "\n"
            logs_b, _, calls_b = self.run_gw(
                {"lxc-obs-nas-restore-drill": fail_b}, state_init="lxc-nas-restore-drill=5\n",
                extra_env={"GW_NOTIFY_COOLDOWN_FILE": cd_path})
            self.assertTrue(any(l.get("node") == "lxc-nas-restore-drill" and l.get("alert") == "sent" for l in logs_b))
            self.assertTrue(len(calls_b) >= 1)

    def test_send_alert_uses_alert_endpoint_and_only_reports_sent_on_2xx(self):
        failing = json.dumps({"ts": iso_now(), "ok": False, "status": "failed"}) + "\n"
        logs_ok, _, calls_ok = self.run_gw(
            {"lxc-obs-nas-backup": failing}, state_init="lxc-nas-backup=2\n")
        rows = [l for l in logs_ok if l.get("alert") is not None and l.get("node") == "lxc-nas-backup"]
        self.assertTrue(rows, msg=str(logs_ok))
        self.assertEqual(rows[-1].get("alert"), "sent")
        self.assertEqual(rows[-1].get("http_code"), 200)
        self.assertEqual([l for l in logs_ok if l.get("node") == "_summary"][-1].get("send_alert_failed"), 0)
        self.assertTrue(any(":9099/alert" in c and "--noproxy" in c for c in calls_ok), msg=str(calls_ok))

        logs_404, _, _ = self.run_gw(
            {"lxc-obs-nas-backup": failing}, state_init="lxc-nas-backup=2\n",
            extra_env={"FAKE_HTTP_CODE": "404"})
        rows404 = [l for l in logs_404 if l.get("alert") is not None and l.get("node") == "lxc-nas-backup"]
        self.assertTrue(rows404)
        self.assertEqual(rows404[-1].get("alert"), "failed")
        self.assertEqual(str(rows404[-1].get("http_code")), "404")
        self.assertEqual([l for l in logs_404 if l.get("node") == "_summary"][-1].get("send_alert_failed"), 1)
        self.assertFalse(any(l.get("alert") == "sent" for l in rows404))

        logs_conn, _, _ = self.run_gw(
            {"lxc-obs-nas-backup": failing}, state_init="lxc-nas-backup=2\n",
            extra_env={"FAKE_CURL_RC": "7"})
        rows_c = [l for l in logs_conn if l.get("alert") is not None and l.get("node") == "lxc-nas-backup"]
        self.assertEqual(rows_c[-1].get("alert"), "failed")

    def test_i9_forensics_host_offline_suppressed_but_online_fault_alerts(self):
        host_down = json.dumps({
            "checked_at": iso_now(), "ok": False,
            "i9_reachable": False, "verdict": "i9-unreachable",
        }) + "\n"
        logs, _, curl_calls = self.run_gw(
            {"i9-forensics-health": host_down}, state_init="i9-forensics-health=40\n")
        row = [l for l in logs if l.get("node") == "i9-forensics-health"][0]
        self.assertEqual(row["status"], "ok", msg=str(row))
        self.assertEqual(row["sem_ok"], 1)
        self.assertEqual(curl_calls, [])

        online_fault = json.dumps({
            "checked_at": iso_now(), "ok": False,
            "i9_reachable": True, "verdict": "forwarder-dead", "forwarder_active": "inactive",
        }) + "\n"
        logs2, _, curl_calls2 = self.run_gw(
            {"i9-forensics-health": online_fault}, state_init="i9-forensics-health=2\n")
        row2 = [l for l in logs2 if l.get("node") == "i9-forensics-health"][0]
        self.assertEqual(row2["status"], "alerting")
        self.assertTrue(len(curl_calls2) >= 1)

    def test_scripts_drift_ignores_node_unreachable_but_flags_real_drift(self):
        unreachable_only = json.dumps({
            "ts": iso_now(), "ok": False, "in_sync": 22, "total_selected": 23,
            "drifted": [], "unreachable_hosts": [{"live_host": "unit-node-04 (i9)"}],
        }) + "\n"
        logs, _, curl_calls = self.run_gw(
            {"monitoring-scripts-drift": unreachable_only}, state_init="scripts-drift=30\n")
        row = [l for l in logs if l.get("node") == "scripts-drift"][0]
        self.assertEqual(row["status"], "ok", msg=str(row))
        self.assertEqual(row["sem_ok"], 1)
        self.assertEqual(curl_calls, [])

        real_drift = json.dumps({
            "ts": iso_now(), "ok": False, "in_sync": 22, "total_selected": 23,
            "drifted": [{"file": "push.py", "live_host": "h", "live_path": "/x", "expected_sha256": "a", "actual_sha256": "b"}],
            "unreachable_hosts": [],
        }) + "\n"
        logs2, _, curl_calls2 = self.run_gw(
            {"monitoring-scripts-drift": real_drift}, state_init="scripts-drift=2\n")
        row2 = [l for l in logs2 if l.get("node") == "scripts-drift"][0]
        self.assertEqual(row2["status"], "alerting")
        self.assertTrue(len(curl_calls2) >= 1)

    def test_failed_status_without_ok_field_is_sem_failure(self):
        content = json.dumps({"ts": iso_now(), "status": "failed", "error": "nas write failed"}) + "\n"
        logs, _, _ = self.run_gw({"lxc-obs-nas-backup": content})
        row = [l for l in logs if l.get("node") == "lxc-nas-backup"][0]
        self.assertEqual(row["sem_ok"], 0)
        self.assertNotEqual(row["status"], "ok")

    def test_dry_run_ok_receipt_is_not_treated_as_real_backup(self):
        content = (json.dumps({"ts": iso_now(-5), "status": "already-verified", "ok": True, "nas_verified": True}) + "\n"
                   + json.dumps({"ts": iso_now(), "status": "dry-run-ok"}) + "\n")
        logs, _, _ = self.run_gw({"lxc-obs-nas-backup": content})
        row = [l for l in logs if l.get("node") == "lxc-nas-backup"][0]
        self.assertEqual(row["sem_ok"], 0)
        self.assertNotEqual(row["status"], "ok")

    def test_already_verified_status_with_nas_verified_stays_ok(self):
        content = json.dumps({"ts": iso_now(), "status": "already-verified", "nas_verified": True}) + "\n"
        logs, _, _ = self.run_gw({"lxc-obs-nas-backup": content})
        row = [l for l in logs if l.get("node") == "lxc-nas-backup"][0]
        self.assertEqual(row["sem_ok"], 1)
        self.assertEqual(row["status"], "ok")

    def test_fresh_ok_true_cron_receipt_stays_ok(self):
        good = json.dumps({"ts": iso_now(), "ok": True}) + "\n"
        logs, _, _ = self.run_gw({"lxc-obs-nas-restore-drill": good})
        row = [l for l in logs if l.get("node") == "lxc-nas-restore-drill"][0]
        self.assertEqual(row["status"], "ok", msg=str(row))
        self.assertEqual(row["sem_ok"], 1)


class GuardWatchdogHardeningTests(GuardWatchdogTests):
    def test_fresh_lock_skips_without_writing_or_kickstarting(self):
        logs, calls, _ = self.run_gw({}, pre_lock_age=10)
        self.assertEqual(logs, [])
        self.assertFalse(any(a and a[0] == "kickstart" for a in calls))
        self.assertTrue(self._lock_exists_after_run, "未获取到锁时不得删除他人持有的锁")

    def test_stale_lock_taken_over_and_released_after_run(self):
        logs, _, _ = self.run_gw({}, pre_lock_age=1200)
        summaries = [l for l in logs if l.get("node") == "_summary"]
        self.assertTrue(summaries and summaries[-1]["checked"] == 13)
        self.assertFalse(self._lock_exists_after_run, "跑完后必须释放自己持有的锁")

    def test_dry_run_without_explicit_paths_leaves_prod_files_untouched(self):
        import subprocess as sp
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            prod_log = home / ".local/state/fleet-ops/guard-watchdog.jsonl"
            prod_state = home / ".local/state/fleet-ops/guard-watchdog.state"
            prod_log.parent.mkdir(parents=True)
            prod_log.write_text('{"prod":"sentinel"}\n')
            prod_state.write_text("backup-verify=5\n")
            for rel in ("net-heal.jsonl", "task-audit.jsonl", "tailscale-guard.jsonl", "backup-verify.jsonl",
                        "offsite-verify.jsonl", "i9-forensics-health.jsonl", "monitoring-scripts-drift.jsonl",
                        "lxc-obs-nas-backup.jsonl"):
                (home / ".local/state/fleet-ops" / rel).write_text(healthy_round())
            (home / ".local/state/grafana-backup").mkdir(parents=True)
            (home / ".local/state/grafana-backup/backup.jsonl").write_text(healthy_round())
            (home / ".local/state/prometheus-backup").mkdir(parents=True)
            (home / ".local/state/prometheus-backup/backup.jsonl").write_text(healthy_round())
            (home / ".local/state/fleet-ops/lxc-obs-nas-restore-drill.jsonl").write_text(healthy_round())
            env = dict(os.environ, HOME=str(home), PATH="/usr/bin:/bin",
                       GW_LAUNCHCTL_BIN="/usr/bin/true")
            r = sp.run(["/bin/bash", str(SCRIPT), "--dry-run"], env=env, capture_output=True, text=True,
                       timeout=30, stdin=sp.DEVNULL)
            self.assertEqual(r.returncode, 0, msg=r.stderr)
            self.assertEqual(prod_log.read_text(), '{"prod":"sentinel"}\n', "默认 dry-run 不得写生产日志")
            self.assertEqual(prod_state.read_text(), "backup-verify=5\n", "默认 dry-run 不得清生产失败计数")

    def test_hung_launchctl_kickstart_capped_and_completes(self):
        import time as _t
        hang_lc = (
            "#!/bin/bash\n"
            "if [ \"$1\" = \"list\" ]; then echo '1\t0\tsh.brew.grafana'; exit 0; fi\n"
            "if [ \"$1\" = \"kickstart\" ]; then /bin/sleep 30; exit 0; fi\n"
            "exit 0\n"
        )
        stale = json.dumps({"ts": iso_now(-3600), "node": "x"}) + "\n"
        t0 = _t.monotonic()
        logs, _, _ = self.run_gw(
            {"net-heal": stale},
            launchctl_body=hang_lc,
            extra_env={"GW_LC_TIMEOUT_SEC": "1"},
        )
        dt = _t.monotonic() - t0
        self.assertLess(dt, 30, f"挂死 launchctl 未被封顶（耗时 {dt:.1f}s）")
        self.assertTrue(any(l.get("node") == "_summary" for l in logs), "超时后仍须完成整轮检查")


class GuardWatchdogRoundBoundaryTests(unittest.TestCase):
    run_gw = GuardWatchdogTests.run_gw

    def test_trailing_alert_row_with_newer_ts_not_treated_as_empty_round(self):
        t0 = iso_now(-120)
        t_alert = iso_now(-118)
        rows = [
            {"ts": t0, "node": "bot-01", "status": "up"},
            {"ts": t0, "node": "bot-02", "status": "up"},
            {"ts": t0, "node": "_summary", "status": "up=23/down=1", "checked": 24},
            {"ts": t_alert, "node": "_alert", "status": "sent"},
        ]
        content = "\n".join(json.dumps(r) for r in rows) + "\n"
        logs, calls, _ = self.run_gw({"net-heal": content}, kick_map={})
        nh = [l for l in logs if l.get("node") == "net-heal"][0]
        self.assertEqual(nh["status"], "ok", msg=f"尾部 _alert 时间戳略晚不应误判空轮: {nh}")
        self.assertFalse(any(a[0] == "kickstart" and "fleet-net-heal" in a[-1] for a in calls),
                         "健康轮不应被 kickstart")


class GuardWatchdogBackupSemanticTests(unittest.TestCase):
    run_gw = GuardWatchdogTests.run_gw

    def test_offsite_summary_fail_triggers_kickstart_and_alert_without_unbound_crash(self):
        bad = json.dumps({"ts": iso_now(), "item": "summary", "status": "fail", "detail": "2 ok / 1 fail"}) + "\n"
        logs, calls, _ = self.run_gw({"offsite-verify": bad}, kick_map={"noop": "/nonexistent"})
        row = [l for l in logs if l.get("node") == "offsite-verify"][0]
        self.assertEqual(row["sem_ok"], 0, msg=str(row))
        self.assertNotEqual(row["status"], "ok")
        self.assertTrue(any(a[0] == "kickstart" and "com.genesis.offsite-verify" in a[-1] for a in calls))

        logs2, _, curl2 = self.run_gw({"offsite-verify": bad}, kick_map={"noop": "/nonexistent"},
                                      state_init="offsite-verify=1\n")
        row2 = [l for l in logs2 if l.get("node") == "offsite-verify"][0]
        self.assertEqual(row2["status"], "alerting", msg=str(row2))
        self.assertEqual(row2["sem_ok"], 0)
        self.assertTrue(any("GuardWatchdogStale" in c and "offsite-verify" in c for c in curl2), msg=str(curl2))

    def test_offsite_real_healthy_summary_stays_ok(self):
        good = json.dumps({"ts": iso_now(), "item": "summary", "status": "ok", "detail": "3 ok / 0 fail"}) + "\n"
        logs, calls, curl = self.run_gw({"offsite-verify": good}, kick_map={})
        row = [l for l in logs if l.get("node") == "offsite-verify"][0]
        self.assertEqual(row["status"], "ok")
        self.assertEqual(row["sem_ok"], 1)
        self.assertEqual(curl, [])

    def test_trailing_item_after_summary_or_stale_summary_ts_is_sem_bad(self):
        # 半途中断/失败后追加 item，最后一行不是 summary
        trailing = (json.dumps({"ts": iso_now(), "item": "summary", "status": "ok"}) + "\n"
                    + json.dumps({"ts": iso_now(), "item": "nas-tsdb", "status": "fail"}) + "\n")
        logs, _, _ = self.run_gw({"offsite-verify": trailing}, kick_map={})
        row = [l for l in logs if l.get("node") == "offsite-verify"][0]
        self.assertEqual(row["sem_ok"], 0)
        # 文件 mtime 很新但 summary 自身 ts 超龄（旧 summary 被新写入/触碰文件掩盖）
        old_summary = json.dumps({"ts": iso_now(-40 * 3600), "item": "summary", "status": "ok"}) + "\n"
        logs2, _, _ = self.run_gw({"offsite-verify": old_summary}, kick_map={})
        row2 = [l for l in logs2 if l.get("node") == "offsite-verify"][0]
        self.assertEqual(row2["sem_ok"], 0)

    def test_backup_verify_fail_summary_is_sem_bad(self):
        bad = json.dumps({"ts": iso_now(), "item": "summary", "status": "fail", "detail": "4 ok / 1 fail"}) + "\n"
        logs, _, _ = self.run_gw({"backup-verify": bad}, kick_map={})
        row = [l for l in logs if l.get("node") == "backup-verify"][0]
        self.assertEqual(row["sem_ok"], 0)
        self.assertNotEqual(row["status"], "ok")

    def test_grafana_backup_zero_rows_or_bytes_is_sem_bad(self):
        bad = json.dumps({"ts": iso_now(), "db_bytes": 0, "ds_rows": 0, "config_bytes": 10}) + "\n"
        logs, _, _ = self.run_gw({".local/state/grafana-backup/backup.jsonl": bad}, kick_map={})
        row = [l for l in logs if l.get("node") == "grafana-backup"][0]
        self.assertEqual(row["sem_ok"], 0)

    def test_tsdb_backup_verify_failed_is_sem_bad(self):
        bad = json.dumps({"ts": iso_now(), "bytes": 500, "verify": "failed"}) + "\n"
        logs, _, curl2 = self.run_gw(
            {".local/state/prometheus-backup/backup.jsonl": bad}, state_init="tsdb-backup=1\n")
        row = [l for l in logs if l.get("node") == "tsdb-backup"][0]
        self.assertEqual(row["sem_ok"], 0)
        self.assertEqual(row["status"], "alerting")
        self.assertTrue(any("GuardWatchdogStale" in c for c in curl2))


if __name__ == "__main__":
    unittest.main()
