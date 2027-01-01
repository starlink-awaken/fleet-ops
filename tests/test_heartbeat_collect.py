import os
import sys
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import collect  # noqa: E402
import heartbeat  # noqa: E402

THR = {"disk_used_pct": {"warn": 80, "crit": 90}, "mem_used_pct": {"warn": 90, "crit": 97},
       "load_per_core": {"warn": 2.0, "crit": 4.0}}

LINUX = """os=Linux
load1=0.50
cores=4
mem_total_kb=16000000
mem_avail_kb=8000000
uptime_s=3600
disk_pct=42
v6_addr=
"""
MAC = """os=Darwin
load1=18.60
cores=10
mem_free_pct=37
uptime_s=482000
disk_pct=86
v6_addr=2001:db8::1
v6_egress=1
"""


class HeartbeatTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FLEET_OPS_STATE"] = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()
        os.environ.pop("FLEET_OPS_STATE", None)

    def test_declared_but_never_seen_is_failure(self):
        r = heartbeat.evaluate([{"name": "job", "host": "me", "ttl": 60}], 1.5, "me", now=1000)
        # never-beaten = 声明了但执行体没落地: 仍是失败, 但带 never 标记(告警层降级 warn)
        self.assertFalse(r[0]["ok"])
        self.assertTrue(r[0]["never"])
        self.assertIn("从未出现", r[0]["reason"])

    def test_fresh_and_stale(self):
        heartbeat.beat("job", host="me", now=1000)
        e = [{"name": "job", "host": "me", "ttl": 60}]
        self.assertTrue(heartbeat.evaluate(e, 1.5, "me", now=1080)[0]["ok"])      # 80s <= 90s
        self.assertFalse(heartbeat.evaluate(e, 1.5, "me", now=1100)[0]["ok"])     # 100s > 90s

    def test_only_own_host_entries_are_evaluated(self):
        e = [{"name": "job", "host": "other", "ttl": 60}]
        self.assertEqual(heartbeat.evaluate(e, 1.5, "me", now=1000), [])

    def test_file_source_uses_mtime(self):
        f = Path(self.tmp.name) / "receipt.json"
        e = [{"name": "j", "host": "me", "ttl": 60, "source": f"file:{f}"}]
        self.assertFalse(heartbeat.evaluate(e, 1.5, "me")[0]["ok"])  # 文件不存在 = 从未出现
        f.write_text("{}")
        self.assertTrue(heartbeat.evaluate(e, 1.5, "me")[0]["ok"])


class RemoteNotifyTests(unittest.TestCase):
    def test_remote_command_quotes_every_argument(self):
        cmd = heartbeat.remote_notify_cmd("send", "--msg", "a b; rm -rf /", "--host", "studio-01")
        self.assertIn("tools/notify.py send --msg 'a b; rm -rf /' --host studio-01", cmd)
        self.assertTrue(cmd.startswith("cd ~/Project/fleet-ops"))


class CollectTests(unittest.TestCase):
    def test_parse_linux(self):
        m = collect.parse_probe(LINUX)
        self.assertEqual(m["mem_used_pct"], 50.0)
        self.assertEqual(m["load_per_core"], 0.12)
        self.assertEqual(m["disk_used_pct"], 42.0)
        self.assertNotIn("v6_addr", m)

    def test_parse_macos(self):
        m = collect.parse_probe(MAC)
        self.assertEqual(m["mem_used_pct"], 63.0)
        self.assertEqual(m["disk_used_pct"], 86.0)
        self.assertEqual(m["v6_addr"], "2001:db8::1")
        self.assertIs(m["v6_egress"], True)

    def test_breaches_use_thresholds(self):
        b = collect.breaches(collect.parse_probe(MAC), THR)
        self.assertEqual(b["disk"][0], "warn")   # 86 >= 80, < 90
        self.assertIsNone(b["mem"])
        self.assertIsNone(b["load"])             # 1.86 < 2.0

    def test_crit_threshold(self):
        b = collect.breaches({"disk_used_pct": 95.0}, THR)
        self.assertEqual(b["disk"][0], "crit")

    def test_breaches_security_corner(self):
        """安全角: sshbrute 数值阈值 + f2b/pwauth 开关型(2026-11-04 前只采集不告警的缺口)"""
        # 2026-12-05 口径订正: 告警源换成"近 10 分钟失败数"(sshbrute_10m)。
        # 旧口径用今日累计(公网 VPS 必然单调爬升)⇒ 每台公网机天天 crit, 失去意义。
        thr = {"sshbrute_10m": {"warn": 100, "crit": 300}}
        self.assertIsNone(collect.breaches({"sshbrute_10m": 30}, thr)["sshbrute"])
        self.assertEqual(collect.breaches({"sshbrute_10m": 150}, thr)["sshbrute"][0], "warn")
        self.assertEqual(collect.breaches({"sshbrute_10m": 400}, thr)["sshbrute"][0], "crit")
        # 今日累计降为趋势指标, 不再参与告警判定
        self.assertNotIn("sshbrute", collect.breaches({"sshbrute_today": 9999}, thr))
        # f2b: down 才告警, up 正常, 未采集(未装)不进结果
        self.assertEqual(collect.breaches({"f2b": "down"}, {})["f2b"][0], "warn")
        self.assertIsNone(collect.breaches({"f2b": "up"}, {})["f2b"])
        self.assertNotIn("f2b", collect.breaches({}, {}))
        # pwauth: 开(=1)即 crit(加固回退), 关(=0)正常
        self.assertEqual(collect.breaches({"pwauth": 1}, {})["pwauth"][0], "crit")
        self.assertIsNone(collect.breaches({"pwauth": 0}, {})["pwauth"])

    def test_zone_outages(self):
        """群体失联(2026-12-10 放宽, 台账 §0.31 第一层): 旧口径是「同 zone 全灭才报」。

        ⚠ 口径变更(有意): 现在是「失联数 ≥ min_down **且** 失联率 ≥ min_ratio」⇒ ⇒
        「大面积失联但没全灭」也能报出来 ⇒ ⇒ 「3/4 台失联」现在**会**报(旧口径不报)。
        ⚠ 用「且」而不是「或」: 「或」会把「3 台真的坏了」也升成域级 crit ⇒ ⇒ 宁可漏报。
        """
        zo = collect.zone_outages
        thr = {"zone_outage": {"min_down": 3, "min_ratio": 60}}
        up, dn = {"state": "up"}, {"state": "down"}

        def hosts(zone, n, status="active"):
            return [{"zone": zone, "status": status, "id": f"{zone}-{i}"} for i in range(n)]

        # lab 全灭(13 台取样 4) → 报
        row = zo(hosts("lab", 4), [dn] * 4, thr)["lab"]
        self.assertEqual((row["down"], row["total"], row["ratio"]), (4, 4, 100.0))
        self.assertEqual(row["hosts"], ["lab-0", "lab-1", "lab-2", "lab-3"])
        # 大面积但没全灭(3/4 = 75%) → **现在报**(旧口径不报)⇒ ⇒ 这正是放宽要补的洞
        row = zo(hosts("lab", 4), [dn, dn, dn, up], thr)["lab"]
        self.assertEqual((row["down"], row["total"], row["ratio"]), (3, 4, 75.0))
        self.assertEqual(row["hosts"], ["lab-0", "lab-1", "lab-2"])
        # 台数不够(2/4)→ 不报
        self.assertEqual(zo(hosts("lab", 4), [dn, dn, up, up], thr), {})
        # 比例不够(3/22 = 14%)→ 不报(3 台真坏了不算域级事件)
        self.assertEqual(zo(hosts("lab", 22), [dn] * 3 + [up] * 19, thr), {})
        # optional 不参与: 剩 0 台 active → 不报
        self.assertEqual(zo(hosts("lab", 4, "optional"), [dn] * 4, thr), {})
        # <3 台的小 zone 全灭 → 不报(统计意义不足)
        self.assertEqual(zo(hosts("home", 2), [dn, dn], thr), {})
        # noaccess 也算失联形态
        row = zo(hosts("lab", 3), [dn, {"state": "noaccess"}, dn], thr)["lab"]
        self.assertEqual(row["down"], 3)
        # 阈值组缺失 → 用保守缺省(全灭才报), 不乱报
        self.assertEqual(zo(hosts("lab", 4), [dn, dn, dn, up], {}), {})

    def test_zone_outage_message(self):
        """域级键文案: 全灭 ⇒ 「网段断电/出口故障」; 部分 ⇒ 台数/比例 + 清单。"""
        full = collect.zone_outage_message("lab", {"down": 4, "total": 4, "ratio": 100.0,
                                                   "hosts": ["a", "b", "c", "d"]})
        self.assertIn("全员失联", full)
        self.assertIn("网段断电", full)
        part = collect.zone_outage_message("lab", {"down": 3, "total": 4, "ratio": 75.0,
                                                   "hosts": ["a", "b", "c"]})
        self.assertIn("3/4", part)
        self.assertIn("75%", part)
        self.assertIn("a, b, c", part)
        self.assertNotIn("网段断电", part)

    def test_ssh_failure_classification(self):
        c = collect.classify_failure
        self.assertEqual(c("ssh: connect to host x port 22: Connection refused"), "noaccess")
        self.assertEqual(c("user@x: Permission denied (publickey)."), "noaccess")
        self.assertEqual(c("ssh: connect to host x port 22: Operation timed out"), "down")
        self.assertEqual(c("ssh: connect to host x port 22: No route to host"), "down")

    def test_pick_ssh_name_tries_all_names(self):
        h = {"id": "infer-01", "ssh_alias": "mbp-ts", "aliases": ["mbp", "macbook-pro-brew"]}
        self.assertEqual(collect.pick_ssh_name(h, resolves=lambda n: n == "mbp"), "mbp")
        self.assertEqual(collect.pick_ssh_name(h, resolves=lambda n: n == "mbp-ts"), "mbp-ts")
        self.assertIsNone(collect.pick_ssh_name(h, resolves=lambda n: False))

    def test_reach_severity_levels(self):
        r = {"reach": {"active": "crit", "optional": "info", "mobile": "warn", "noaccess": "warn", "confirm": 2}}
        sev = collect.reach_severity
        self.assertEqual(sev({"status": "active", "zone": "home"}, "down", r), "crit")
        self.assertEqual(sev({"status": "active", "zone": "mobile"}, "down", r), "warn")
        self.assertEqual(sev({"status": "optional", "zone": "home"}, "down", r), "info")
        self.assertEqual(sev({"status": "active", "zone": "home"}, "noaccess", r), "warn")

    def test_expected_offline_is_not_a_fault(self):
        """清单声明 expected_offline(人工临时关机)⇒ 不可达属预期, 不按宕机叫醒。"""
        r = {"reach": {"active": "crit", "optional": "info", "expected": "info",
                       "mobile": "warn", "noaccess": "warn", "confirm": 2}}
        sev = collect.reach_severity
        self.assertEqual(sev({"status": "active", "zone": "home", "expected_offline": True}, "down", r), "info")
        # noaccess(对端有响应只是采不到)优先于 expected_offline
        self.assertEqual(sev({"status": "active", "zone": "home", "expected_offline": True}, "noaccess", r), "warn")
        # 未声明时仍是 crit
        self.assertEqual(sev({"status": "active", "zone": "home"}, "down", r), "crit")

    def test_egress_parsed_and_only_gateway_role_alerts(self):
        m = collect.parse_probe(LINUX + "egress=0\n")
        self.assertIs(m["egress"], False)
        thr = dict(THR, egress={"alert_roles": ["lab-gw"]})
        self.assertEqual(collect.breaches(m, thr, role="lab-gw")["egress"][0], "crit")
        self.assertNotIn("egress", collect.breaches(m, thr, role="worker"))  # 其余角色只展示
        self.assertIsNone(collect.breaches(dict(m, egress=True), thr, role="lab-gw")["egress"])

    def test_missing_metrics_not_evaluated(self):
        self.assertEqual(collect.breaches({"os": "Linux"}, THR), {})


if __name__ == "__main__":
    unittest.main()
