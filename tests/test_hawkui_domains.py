"""观察域投影( hawkui/domains.py )的离线合同。

护的是这四条最容易回归的语义:
  1. "没采到" ≠ "正常" —— 契约内不可达(expected / not_collected)记 none, 不是 ok;
     过期数据(age > 2×周期)记 stale 且**不参与阈值判定**。
  2. 判定只用 thresholds.toml 的规则, 模块内不硬编码任何阈值数值。
  3. 台账声明未挂载的卷是**已知状态**, 不是故障 —— 不能报成异常;
     台账说已挂载而现场没有 ⇒ 那才是真不一致(warn)。
  4. 两个数据通道(采集器 / 面板直读)不混淆: 采集器优先, 每个指标都带来源标注。

样本用真实阈值数值(config/thresholds.toml 现值)与真实清单形状。
"""
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

from hawkui import domains
from hawkui.domains import (
    build_domains, compute_domain, load_manifest, network_domain, parse_mounts,
    storage_domain, volume_key,
)

RULES = [
    {"metric": "disk_used_pct", "op": ">=", "value": 80, "severity": "warn"},
    {"metric": "disk_used_pct", "op": ">=", "value": 90, "severity": "crit"},
    {"metric": "swap_used_pct", "op": ">=", "value": 60, "severity": "warn"},
    {"metric": "swap_used_pct", "op": ">=", "value": 90, "severity": "crit"},
    {"metric": "temp_c", "op": ">=", "value": 75, "severity": "warn"},
    {"metric": "temp_c", "op": ">=", "value": 85, "severity": "crit"},
    # 卷用量走【前缀组】: 键名带挂载点(动态), 采集器逐键匹配不到
    {"metric": "vol_used_pct", "op": ">=", "value": 80, "severity": "warn"},
    {"metric": "vol_used_pct", "op": ">=", "value": 90, "severity": "crit"},
    {"metric": "dns_poison_fail", "op": ">=", "value": 0.5, "severity": "warn"},
    {"metric": "therm_pressure", "op": ">=", "value": 0.5, "severity": "warn"},
    {"metric": "therm_pressure", "op": ">=", "value": 1.5, "severity": "crit"},
]

RAW = {
    "disk_used_pct": {"warn": 80, "crit": 90},
    "vol_used_pct": {"warn": 80, "crit": 90},
    "egress": {"primary_gw": "192.168.77.1"},
}

INVENTORY = {
    "bot-02": {"display_name": "单位 Bot 02", "access_name": "unit-bot-02",
               "zone": "lab", "role": "worker", "tier": "T2"},
    "home-nas-01": {"display_name": "家庭 NAS", "access_name": "home-nas-01",
                    "zone": "home", "role": "nas", "tier": "T2"},
}


def host(**kw):
    base = {"state": "up", "status": "up", "observed_at": 1000.0,
            "observation_age_s": 30.0, "fault_layer": "ok",
            "observation_source": {"collector": "unit-mac-03", "transport": "tailnet"}}
    base.update(kw)
    return base


class MetricJudgement(unittest.TestCase):
    def test_missing_value_is_none_not_ok(self):
        d = compute_domain({"h": host()}, {}, RULES, now=1000.0)
        view = d["objects"][0]["metrics"]["temp_c"]
        self.assertEqual(view["status"], "none")
        self.assertFalse(view["collected"])
        self.assertIsNone(view["value"])

    def test_value_without_rule_is_not_judged(self):
        """没有阈值的指标 ⇒ 无从判定 ⇒ none(不能默认 ok)。

        fan_rpm 有值但 thresholds.toml 里没有它的组(风扇停转在 macOS 上是正常的,
        故意不设阈值)⇒ 只能显示, 不能判定。
        """
        d = compute_domain({"h": host(fan_rpm=1796)}, {}, RULES, now=1000.0)
        view = d["objects"][0]["metrics"]["fan_rpm"]
        self.assertTrue(view["collected"])
        self.assertEqual(view["status"], "none")
        self.assertIsNone(view["threshold"])

    def test_two_tier_thresholds(self):
        d = compute_domain({"h": host(temp_c=78)}, {}, RULES, now=1000.0)
        view = d["objects"][0]["metrics"]["temp_c"]
        self.assertEqual(view["status"], "warn")
        self.assertEqual(view["threshold"], 75)
        d2 = compute_domain({"h": host(temp_c=90)}, {}, RULES, now=1000.0)
        view2 = d2["objects"][0]["metrics"]["temp_c"]
        self.assertEqual(view2["status"], "crit")
        self.assertEqual(view2["threshold"], 85)

    def test_breach_reason_names_the_metric(self):
        d = compute_domain({"h": host(swap_used_pct=95)}, {}, RULES, now=1000.0)
        obj = d["objects"][0]
        self.assertEqual(obj["status"], "crit")
        self.assertTrue(any("swap_used_pct=95" in i and "阈值 90" in i for i in obj["issues"]))


class ThermalPressure(unittest.TestCase):
    """macOS 热压力级别(macOS 26+ 唯一能取到的热信号)。"""

    def test_levels_are_judged_by_thresholds(self):
        d = compute_domain({"h": host(therm_pressure=0)}, {}, RULES, now=1000.0)
        view = d["objects"][0]["metrics"]["therm_pressure"]
        self.assertEqual(view["status"], "ok")
        self.assertEqual(view["label"], "名义")
        d = compute_domain({"h": host(therm_pressure=1)}, {}, RULES, now=1000.0)
        self.assertEqual(d["objects"][0]["metrics"]["therm_pressure"]["status"], "warn")
        d = compute_domain({"h": host(therm_pressure=2)}, {}, RULES, now=1000.0)
        view = d["objects"][0]["metrics"]["therm_pressure"]
        self.assertEqual(view["status"], "crit")
        self.assertEqual(view["label"], "严重")
        d = compute_domain({"h": host(therm_pressure=3)}, {}, RULES, now=1000.0)
        view = d["objects"][0]["metrics"]["therm_pressure"]
        self.assertEqual(view["status"], "crit")
        self.assertEqual(view["label"], "危急")

    def test_missing_value_is_not_judged(self):
        d = compute_domain({"h": host()}, {}, RULES, now=1000.0)
        view = d["objects"][0]["metrics"]["therm_pressure"]
        self.assertFalse(view["collected"])
        self.assertNotIn("label", view)


class FreshnessAndReach(unittest.TestCase):
    def test_stale_sample_is_not_judged(self):
        """过期数据不该报警, 也不该掩盖 —— 记 stale 且不判阈值。"""
        old = host(temp_c=99, observation_age_s=1200, observed_at=-200.0)
        d = compute_domain({"h": old}, {}, RULES, now=1000.0)
        obj = d["objects"][0]
        self.assertEqual(obj["status"], "stale")
        self.assertEqual(obj["metrics"]["temp_c"]["status"], "none")
        self.assertTrue(any("数据过期" in i for i in obj["issues"]))

    def test_contract_not_collected_is_not_ok(self):
        """按契约不采集 ⇒ none(未采集), 绝不能算"正常"。"""
        h = host(state="skipped", status="skipped", fault_layer="not_collected")
        d = compute_domain({"h": h}, {}, RULES, now=1000.0)
        obj = d["objects"][0]
        self.assertEqual(obj["status"], "none")
        self.assertTrue(any("按契约未采集" in i for i in obj["issues"]))

    def test_transient_failure_is_warn_not_fault(self):
        h = host(state="down", status="down", fault_layer="transient")
        d = compute_domain({"h": h}, {}, RULES, now=1000.0)
        self.assertEqual(d["objects"][0]["status"], "warn")

    def test_metric_breach_is_not_reported_as_collection_failure(self):
        """fault 可由指标越线引起 —— 不能一律说成"采集失败"。"""
        h = host(state="up", status="crit", fault_layer="fault", temp_c=95)
        d = compute_domain({"h": h}, {}, RULES, now=1000.0)
        issues = d["objects"][0]["issues"]
        self.assertFalse(any("采集失败" in i for i in issues))
        self.assertTrue(any("temp_c=95" in i for i in issues))


class SourceAnnotation(unittest.TestCase):
    """两个通道不混淆: 采集器优先, 直读兜底, 每个指标都带来源。"""

    def test_collector_wins_over_direct(self):
        direct = {"hosts": {"h": {"temp_c": 40}}, "observed_at": 990.0}
        d = compute_domain({"h": host(temp_c=70)}, {}, RULES, now=1000.0, direct=direct)
        view = d["objects"][0]["metrics"]["temp_c"]
        self.assertEqual(view["value"], 70)
        self.assertEqual(view["source"], "collector")

    def test_direct_fills_missing_metric(self):
        direct = {"hosts": {"h": {"fan_rpm": 1800}}, "observed_at": 990.0}
        d = compute_domain({"h": host()}, {}, RULES, now=1000.0, direct=direct)
        view = d["objects"][0]["metrics"]["fan_rpm"]
        self.assertEqual(view["value"], 1800)
        self.assertEqual(view["source"], "panel-direct")
        self.assertTrue(view["collected"])

    def test_evidence_carries_direct_freshness(self):
        direct = {"hosts": {"h": {"fan_rpm": 1800}}, "observed_at": 990.0}
        d = compute_domain({"h": host()}, {}, RULES, now=1000.0, direct=direct)
        evidence = d["objects"][0]["evidence"]
        self.assertEqual(evidence["direct"]["source"], "panel-direct")
        self.assertEqual(evidence["direct"]["age_s"], 10.0)

    def test_no_value_no_source(self):
        d = compute_domain({"h": host()}, {}, RULES, now=1000.0)
        self.assertIsNone(d["objects"][0]["metrics"]["temp_c"]["source"])


class VolumeKeys(unittest.TestCase):
    def test_key_follows_mount_basename(self):
        self.assertEqual(volume_key("/Volumes/Model"), "vol_MODEL_used_pct")
        self.assertEqual(volume_key("/Volumes/MODEL-STORE"), "vol_MODEL_STORE_used_pct")
        self.assertEqual(volume_key("/Volumes/USBDISPLAY"), "vol_USBDISPLAY_used_pct")

    def test_parse_mounts(self):
        self.assertEqual(parse_mounts("MODEL:42,USBDISPLAY:1"),
                         {"MODEL": 42.0, "USBDISPLAY": 1.0})
        self.assertEqual(parse_mounts(""), {})
        self.assertEqual(parse_mounts("garbage"), {})


class StorageDomain(unittest.TestCase):
    def test_not_mounted_volume_is_known_state_not_fault(self):
        """台账声明未挂载 ⇒ 已知状态, 不是故障(不能报成 warn/crit)。"""
        vols = [{"id": "studio-01-weights", "host": "studio-01", "role": "weights",
                 "mount": "/Volumes/Data", "state": "not-mounted", "uuid": "X"}]
        d = storage_domain({}, vols, RULES, now=1000.0, thresholds_raw=RAW)
        obj = next(o for o in d["objects"] if o["kind"] == "volume")
        self.assertEqual(obj["status"], "none")
        self.assertTrue(any("已知状态" in i for i in obj["issues"]))
        self.assertFalse(any(i.startswith("disk") for i in obj["issues"]))

    def test_declared_mounted_but_absent_is_warn(self):
        """台账说已挂载、现场清单里却没有 ⇒ 真不一致, 要报出来。"""
        vols = [{"id": "control-01-models", "host": "control-01", "role": "models",
                 "mount": "/Volumes/Model", "state": "mounted", "uuid": "X"}]
        hosts = {"control-01": host(vol_mounts="SCRATCH:10")}
        d = storage_domain(hosts, vols, RULES, now=1000.0, thresholds_raw=RAW)
        obj = next(o for o in d["objects"] if o["kind"] == "volume")
        self.assertEqual(obj["status"], "warn")
        self.assertFalse(obj["mounted"])
        self.assertTrue(any("现场未见该卷" in i for i in obj["issues"]))

    def test_missing_volume_list_is_not_a_mount_mismatch(self):
        """没采到卷清单 ⇒ 无从核对挂载一致性 ⇒ 记未采集, 不能说"现场未见"。"""
        vols = [{"id": "control-01-models", "host": "control-01", "role": "models",
                 "mount": "/Volumes/Model", "state": "mounted", "uuid": "X"}]
        d = storage_domain({"control-01": host()}, vols, RULES, now=1000.0, thresholds_raw=RAW)
        obj = next(o for o in d["objects"] if o["kind"] == "volume")
        self.assertEqual(obj["status"], "none")
        self.assertTrue(any("未采集到该机的卷清单" in i for i in obj["issues"]))
        self.assertFalse(any("现场未见" in i for i in obj["issues"]))
        host_obj = next(o for o in d["objects"] if o["kind"] == "volume_host")
        self.assertEqual(host_obj["status"], "none")

    def test_live_volume_usage_uses_prefix_threshold_group(self):
        """卷用量的键名带挂载点 ⇒ 走 [vol_used_pct] 前缀组判定。"""
        vols = [{"id": "control-01-models", "host": "control-01", "role": "models",
                 "mount": "/Volumes/Model", "state": "mounted", "uuid": "X"}]
        hosts = {"control-01": host(vol_mounts="MODEL:85")}
        d = storage_domain(hosts, vols, RULES, now=1000.0, thresholds_raw=RAW)
        obj = next(o for o in d["objects"] if o["kind"] == "volume")
        view = obj["metrics"]["vol_MODEL_used_pct"]
        self.assertTrue(obj["mounted"])
        self.assertEqual(view["value"], 85.0)
        self.assertEqual(view["status"], "warn")
        self.assertEqual(view["threshold"], 80)
        self.assertEqual(view["source"], "collector")

    def test_capacity_managed_false_skips_capacity_judgement(self):
        """台账声明不做容量判定的卷(8.3 MB 显示适配器)⇒ 不套容量线, 只显示用量。"""
        vols = [{"id": "infer-01-aux", "host": "infer-01", "role": "aux",
                 "mount": "/Volumes/USBDISPLAY", "state": "mounted", "uuid": "X",
                 "capacity_managed": False}]
        hosts = {"infer-01": host(vol_mounts="USBDISPLAY:81")}
        d = storage_domain(hosts, vols, RULES, now=1000.0, thresholds_raw=RAW)
        obj = next(o for o in d["objects"] if o["kind"] == "volume")
        view = obj["metrics"]["vol_USBDISPLAY_used_pct"]
        self.assertEqual(view["value"], 81.0)
        self.assertIsNone(view["threshold"])
        self.assertEqual(obj["status"], "ok")
        self.assertIsNone(obj["forecast"])
        self.assertTrue(any("不做容量判定" in i for i in obj["issues"]))

    def test_declared_not_mounted_but_present_is_warn(self):
        """台账说没挂、现场却挂上了 ⇒ 台账过期, 要报出来。"""
        vols = [{"id": "studio-01-weights", "host": "studio-01", "role": "weights",
                 "mount": "/Volumes/Data", "state": "not-mounted", "uuid": "X"}]
        hosts = {"studio-01": host(vol_mounts="DATA:12")}
        d = storage_domain(hosts, vols, RULES, now=1000.0, thresholds_raw=RAW)
        obj = next(o for o in d["objects"] if o["kind"] == "volume")
        self.assertEqual(obj["status"], "warn")
        self.assertTrue(any("台账待更新" in i for i in obj["issues"]))

    def test_unregistered_live_volume_is_reported(self):
        """现场多出没登记的卷 ⇒ 交叉核对要看得见(不能悄悄忽略)。"""
        vols = [{"id": "control-01-models", "host": "control-01", "role": "models",
                 "mount": "/Volumes/Model", "state": "mounted", "uuid": "X"}]
        hosts = {"control-01": host(vol_mounts="MODEL:30,SCRATCH:10")}
        d = storage_domain(hosts, vols, RULES, now=1000.0, thresholds_raw=RAW)
        obj = next(o for o in d["objects"] if o["kind"] == "volume_host")
        self.assertEqual(obj["status"], "warn")
        self.assertTrue(any("多出未登记卷" in i and "SCRATCH" in i for i in obj["issues"]))

    def test_direct_read_is_used_when_collector_is_silent(self):
        """采集器还没带上新探针时, 面板直读兜底(来源标注不同)。"""
        vols = [{"id": "control-01-models", "host": "control-01", "role": "models",
                 "mount": "/Volumes/Model", "state": "mounted", "uuid": "X"}]
        direct = {"hosts": {"control-01": {"vol_mounts": "MODEL:33"}}, "observed_at": 990.0}
        d = storage_domain({"control-01": host()}, vols, RULES, now=1000.0,
                           direct=direct, thresholds_raw=RAW)
        obj = next(o for o in d["objects"] if o["kind"] == "volume")
        view = obj["metrics"]["vol_MODEL_used_pct"]
        self.assertEqual(view["value"], 33.0)
        self.assertEqual(view["source"], "panel-direct")

    def test_root_disk_object_carries_threshold(self):
        hosts = {"bot-02": host(disk_used_pct=93.0)}
        d = storage_domain(hosts, [], RULES, now=1000.0, thresholds_raw=RAW)
        obj = d["objects"][0]
        self.assertEqual(obj["kind"], "root_disk")
        self.assertEqual(obj["status"], "crit")
        self.assertEqual(obj["metrics"]["disk_used_pct"]["threshold"], 90)

    def test_root_disk_forecast_is_attached(self):
        hosts = {"bot-02": host(disk_used_pct=50.0)}
        history = {"bot-02": {"disk_used_pct": [(1000.0 + i * 3600, 40.0 + i) for i in range(12)]}}
        d = storage_domain(hosts, [], RULES, now=1000.0, history=history, thresholds_raw=RAW)
        obj = d["objects"][0]
        self.assertEqual(obj["forecast"]["status"], "ok")
        self.assertIsNotNone(obj["forecast"]["eta_days"])


class NetworkDomain(unittest.TestCase):
    def test_segment_and_facility_objects(self):
        layer = {
            "observed_at": 1000.0,
            "segments": [{"iface": "en0", "cidr": "192.168.77.203/24",
                          "net": "192.168.77.0/24", "gateway": "192.168.77.1",
                          "neighbors": 25, "hosts": 23, "facilities": 2,
                          "facilities_offline": 0, "managed": 0, "unregistered": 0}],
            "devices": [{"ip": "192.168.77.1", "kind": "facility", "alive": True,
                         "mac": "ec:6c:9f:ee:c6:84", "segment": "192.168.77.203/24"}],
        }
        facs = [{"id": "unit-router-01", "kind": "router", "display_name": "单位主路由",
                 "lan_ips": ["192.168.77.1"], "verified_at": "2026-12-04"}]
        d = network_domain(layer, facs, {}, RULES, now=1000.0, thresholds_raw=RAW)
        seg = next(o for o in d["objects"] if o["kind"] == "segment")
        self.assertEqual(seg["gateway"], "192.168.77.1")
        self.assertEqual(seg["status"], "ok")
        facility = next(o for o in d["objects"] if o["kind"] == "facility")
        self.assertEqual(facility["status"], "ok")
        self.assertEqual(facility["ip"], "192.168.77.1")

    def test_offline_facility_is_warn(self):
        facs = [{"id": "unit-switch-01", "kind": "switch", "display_name": "交换机",
                 "lan_ips": ["192.168.77.201"]}]
        d = network_domain({"segments": [], "devices": []}, facs, {}, RULES, now=1000.0,
                           thresholds_raw=RAW)
        obj = next(o for o in d["objects"] if o["kind"] == "facility")
        self.assertEqual(obj["status"], "warn")
        self.assertTrue(any("现场未见" in i for i in obj["issues"]))

    def test_egress_on_backup_path_is_warn(self):
        hosts = {"bot-01": host(egress_via="192.168.77.31"),
                 "bot-02": host(egress_via="192.168.77.1")}
        d = network_domain({"segments": [], "devices": []}, [], hosts, RULES, now=1000.0,
                           thresholds_raw=RAW)
        obj = next(o for o in d["objects"] if o["kind"] == "egress")
        self.assertEqual(obj["status"], "warn")
        self.assertTrue(any("备路" in i for i in obj["issues"]))

    def test_egress_on_primary_path_is_ok(self):
        hosts = {"bot-01": host(egress_via="192.168.77.1")}
        d = network_domain({"segments": [], "devices": []}, [], hosts, RULES, now=1000.0,
                           thresholds_raw=RAW)
        obj = next(o for o in d["objects"] if o["kind"] == "egress")
        self.assertEqual(obj["status"], "ok")

    def test_sentinel_failure_is_reported(self):
        hosts = {"unit-studio-01": host(dns_poison_fail=1),
                 "studio-01": host(dns_poison_fail=0)}
        d = network_domain({"segments": [], "devices": []}, [], hosts, RULES, now=1000.0,
                           thresholds_raw=RAW)
        obj = next(o for o in d["objects"] if o["kind"] == "sentinel"
                   and "DNS" in o["name"])
        self.assertEqual(obj["status"], "warn")
        self.assertTrue(any("unit-studio-01" in i for i in obj["issues"]))


class Manifest(unittest.TestCase):
    def test_load_manifest_reads_four_tables(self):
        toml = (
            '[[host]]\nid = "bot-02"\nzone = "lab"\n\n'
            '[[volume]]\nid = "v1"\nhost = "bot-02"\nrole = "models"\nmount = "/Volumes/M"\n\n'
            '[[facility]]\nid = "unit-router-01"\nkind = "router"\nlan_ips = ["192.168.77.1"]\n\n'
            '[[endpoint]]\nid = "e1"\nhost = "bot-02"\nport = 8080\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "hosts.toml"
            p.write_text(toml)
            m = load_manifest(p)
            self.assertIn("bot-02", m["hosts"])
            self.assertEqual(len(m["volumes"]), 1)
            self.assertEqual(len(m["facilities"]), 1)
            self.assertEqual(len(m["endpoints"]), 1)
            self.assertEqual(load_manifest(Path(tmp) / "missing.toml")["hosts"], {})


class BuildDomains(unittest.TestCase):
    def test_three_domains_present(self):
        payload = build_domains(
            hosts={"bot-02": host(temp_c=40, disk_used_pct=20)},
            inventory=INVENTORY, volumes=[], facilities=[], rules=RULES,
            network_layer={}, now=1000.0,
        )
        self.assertEqual(payload["type"], "observation_domains")
        self.assertEqual(payload["stale_after_s"], 600)
        self.assertEqual(set(payload["domains"]), {"compute", "storage", "network"})
        compute = payload["domains"]["compute"]["objects"][0]
        self.assertEqual(compute["name"], "单位 Bot 02")
        self.assertEqual(compute["site"], "lab")

    def test_storage_metric_not_duplicated_into_compute(self):
        """同一件事不在两个域各摆一张卡(存储域有根盘对象)。"""
        payload = build_domains(
            hosts={"bot-02": host(disk_used_pct=20, dns_poison_fail=0)},
            inventory=INVENTORY, volumes=[], facilities=[], rules=RULES,
            network_layer={}, now=1000.0,
        )
        metrics = payload["domains"]["compute"]["objects"][0]["metrics"]
        self.assertNotIn("disk_used_pct", metrics)
        self.assertNotIn("dns_poison_fail", metrics)


class ThresholdPointComparison(unittest.TestCase):
    """阈值判定口径必须与采集器一致(2026-12-05)。

    采集器 tools/collect.py 的 breaches() 用的是 v >= 阈值;
    面板此前用 v > 阈值 ⇒ 值恰等于阈值时采集器判 crit、面板判 ok。
    """

    def test_threshold_point_uses_same_comparison_as_collector(self):
        """采集器用 >=(tools/collect.py breaches()), 面板此前用 > —— 值恰等于阈值时两边打架。

        2026-12-05: swap_used_pct 恰好 90 时, 采集器判 crit, 面板判 ok。
        """
        rules = [{"metric": "swap_used_pct", "op": ">=", "value": 90, "severity": "crit"}]
        status, hit = domains._metric_status(90, rules)
        self.assertEqual(status, "crit")
        self.assertIsNotNone(hit)


if __name__ == "__main__":
    unittest.main()
