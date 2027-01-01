import json
import os
import sys
import tempfile
import time
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import events  # noqa: E402
import rotate_logs  # noqa: E402


class EventsTests(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        os.environ["FLEET_OPS_STATE"] = str(self.d)

    def test_emit_appends_one_json_line(self):
        events.emit("cycle", "ok", duration=1.234, host="h1")
        events.emit("cycle", "fail", rc=2, detail="boom", host="h1")
        lines = (self.d / "jobs.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(json.loads(lines[1])["rc"], 2)
        self.assertEqual(json.loads(lines[0])["duration_s"], 1.23)

    def test_bad_status_rejected(self):
        with self.assertRaises(ValueError):
            events.emit("x", "maybe", host="h")

    def test_detail_capped_at_500_chars(self):
        events.emit("x", "fail", detail="长" * 3000, host="h")
        rec = json.loads((self.d / "jobs.jsonl").read_text().splitlines()[0])
        self.assertEqual(len(rec["detail"]), 500)

    def test_oversized_line_drops_detail_instead_of_breaking_json(self):
        old, events.MAX_LINE = events.MAX_LINE, 120
        try:
            events.emit("x", "fail", detail="y" * 400, host="h")
        finally:
            events.MAX_LINE = old
        rec = json.loads((self.d / "jobs.jsonl").read_text().splitlines()[0])
        self.assertNotIn("detail", rec)

    def test_read_skips_truncated_line(self):
        f = self.d / "jobs.jsonl"
        f.write_text('{"job":"a","status":"ok"}\n{"job":"b","sta')
        self.assertEqual([r["job"] for r in events.read(f)], ["a"])

    def test_failing_jobs_uses_latest_event_per_job(self):
        now = time.time()
        recs = [{"host": "h", "job": "a", "status": "fail", "ts": now - 10},
                {"host": "h", "job": "a", "status": "ok", "ts": now - 5},   # 已恢复
                {"host": "h", "job": "b", "status": "fail", "ts": now - 5},
                {"host": "h", "job": "c", "status": "fail", "ts": now - 99999}]  # 太旧
        got = events.failing_jobs(recs, since=now - 3600)
        self.assertEqual(list(got), [("h", "b")])


class PruneTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp()).resolve()
        self.log = self.home / "app" / "log"
        self.log.mkdir(parents=True)
        self.now = time.time()

    def _file(self, name, age_days):
        f = self.log / name
        f.write_text("x" * 10)
        t = self.now - age_days * 86400
        os.utime(f, (t, t))
        return f

    def entries(self, days=2):
        return [{"host": "me", "paths": [str(self.log / "*.log")], "prune_after_days": days}]

    def test_only_old_files_listed(self):
        old, new = self._file("old.log", 5), self._file("new.log", 0.1)
        got = [p for p, _ in rotate_logs.prune_targets(self.entries(), "me", now=self.now, home=self.home)]
        self.assertEqual(got, [old])
        self.assertNotIn(new, got)

    def test_other_host_ignored(self):
        self._file("old.log", 5)
        self.assertEqual(rotate_logs.prune_targets(self.entries(), "other", now=self.now, home=self.home), [])

    def test_symlink_and_outside_home_never_touched(self):
        outside = Path(tempfile.mkdtemp()).resolve() / "keep.log"
        outside.write_text("x")
        t = self.now - 99 * 86400
        os.utime(outside, (t, t))
        link = self.log / "link.log"
        link.symlink_to(outside)
        entries = [{"host": "me", "paths": [str(link), str(outside)], "prune_after_days": 1}]
        self.assertEqual(rotate_logs.prune_targets(entries, "me", now=self.now, home=self.home), [])

    def test_prune_entries_not_treated_as_rotate_targets(self):
        self._file("big.log", 5)
        self.assertEqual(rotate_logs.targets(self.entries(), "me"), [])

    def test_recursive_glob(self):
        deep = self.home / "app" / "2026" / "10"
        deep.mkdir(parents=True)
        f = deep / "d.log"
        f.write_text("x")
        t = self.now - 30 * 86400
        os.utime(f, (t, t))
        entries = [{"host": "me", "paths": [str(self.home / "app" / "**" / "*")], "prune_after_days": 14}]
        got = [p for p, _ in rotate_logs.prune_targets(entries, "me", now=self.now, home=self.home)]
        self.assertIn(f, got)


if __name__ == "__main__":
    unittest.main()


class DriftTests(unittest.TestCase):
    def setUp(self):
        import drift_check
        self.dc = drift_check
        self.now = 1_800_000_000.0

    def host(self, **kw):
        base = {"id": "h1", "aliases": [], "status": "active", "reach": "tailnet", "tailnet_name": "h1"}
        base.update(kw)
        return base

    def peer(self, name, online=True, last="0001-01-01T00:00:00Z", ips=("100.1.1.1",)):
        return {"HostName": name, "DNSName": f"{name}.tail.ts.net.", "TailscaleIPs": list(ips),
                "Online": online, "LastSeen": last}

    def kinds(self, peers, hosts):
        return sorted((f["kind"], f["key"]) for f in self.dc.compare(peers, hosts, now=self.now))

    def test_registered_peer_ok(self):
        self.assertEqual(self.kinds([self.peer("h1")], [self.host()]), [])

    def test_match_by_alias_and_ip(self):
        hosts = [self.host(id="control-01", aliases=["mac-mini-brew"], tailnet_name="x")]
        # 别名/IP 可定位资产，但不能掩盖实际 MagicDNS 名称与登记值不同。
        self.assertEqual(self.kinds([self.peer("mac-mini-brew")], hosts), [("tailnet-name", "control-01")])
        hosts = [self.host(id="a", tailnet_name="zzz", tailnet_ip="100.9.9.9")]
        self.assertEqual(self.kinds([self.peer("whatever", ips=("100.9.9.9",))], hosts), [("tailnet-name", "a")])

    def test_mobile_phone_endpoint_is_exempt(self):
        """iPhone 等移动终端按命名计划(§57)不入 inventory ⇒ 不得报 unregistered/stale-offline。"""
        self.assertEqual(self.kinds([self.peer("mobile-phone-01")], []), [])
        old = "2026-01-01T00:00:00Z"
        self.assertEqual(self.kinds([self.peer("mobile-phone-01", False, old)], []), [])
        # ⚠ 豁免只认 mobile-phone-* ⇒ 别的移动端(且不在册)仍要报,不许放宽
        self.assertIn("unregistered", [k for k, _ in self.kinds([self.peer("mobile-mac-09")], [])])

    def test_unregistered_online_peer_warns(self):
        got = self.dc.compare([self.peer("muse")], [self.host()], now=self.now)
        self.assertIn(("unregistered", "warn"), [(f["kind"], f["severity"]) for f in got])

    def test_old_offline_unknown_peer_is_info_recent_is_silent(self):
        old = "2026-01-01T00:00:00Z"   # 距 now 远超 30 天
        recent = "2027-01-14T00:00:00Z"  # now≈2027-01-15
        self.assertEqual([k for k, _ in self.kinds([self.peer("old", False, old)], [])],
                         ["stale-offline"])
        self.assertEqual(self.kinds([self.peer("new", False, recent)], []), [])

    def test_missing_only_for_active_tailnet_hosts(self):
        h = self.host(id="gone", tailnet_name="gone")
        self.assertIn(("missing", "gone"), self.kinds([], [h]))
        # proposed 不触发 active 节点 missing，但已登记的名称缺实测仍须诚实报未知。
        self.assertEqual(self.kinds([], [self.host(id="p", tailnet_name="p", status="proposed")]),
                         [("tailnet-name-unknown", "p")])
        self.assertEqual(self.kinds([], [self.host(id="l", reach="lan", tailnet_name="")]), [])

    def test_key_expiry_warns_at_30d_crits_at_7d_and_skips_tagged(self):
        # now = 2027-01-15T00:00:00Z
        p_ok = {**self.peer("ok"), "KeyExpiry": "2027-04-01T00:00:00Z"}
        p_warn = {**self.peer("warn"), "KeyExpiry": "2027-02-05T00:00:00Z"}   # +21d -> warn
        p_crit = {**self.peer("crit"), "KeyExpiry": "2027-01-20T00:00:00Z"}   # +5d -> crit
        p_exp = {**self.peer("exp"), "KeyExpiry": "2027-01-10T00:00:00Z"}     # -5d -> crit
        p_tag = {**self.peer("tagged"), "KeyExpiry": "2027-01-16T00:00:00Z", "Tags": ["tag:ops"]}
        hosts = [self.host(id=k, tailnet_name=k) for k in ("ok", "warn", "crit", "exp", "tagged")]
        got = self.dc.compare([p_ok, p_warn, p_crit, p_exp, p_tag], hosts, now=self.now)
        by_key = {(f["kind"], f["key"]): f["severity"] for f in got}
        self.assertNotIn(("key-expiry", "ok"), by_key)
        self.assertNotIn(("key-expiry", "tagged"), by_key)
        self.assertEqual(by_key.get(("key-expiry", "warn")), "warn")
        self.assertEqual(by_key.get(("key-expiry", "crit")), "crit")
        self.assertEqual(by_key.get(("key-expiry", "exp")), "crit")
