"""采集器拒收(observation_result=profile_invalid)的可观测性(2026-12-10, 台账 §0.36/§0.41)。

背景(全部实测, 非推断):
  · 2026-12-10 09:46 清单同步把 7 台云区 VPS 的 reach 由 alias 改成 tailnet ⇒ ⇒
    采集器的固定观察者路径**直接拒收**它们(observation_result=profile_invalid)⇒ ⇒
    7 台同时 noaccess, up 从 29 掉到 22。
  · 当时**没有任何检查项**说「这是配置问题」⇒ ⇒ 域级键反而喊「网段断电/出口故障」
    ⇒ ⇒ 喊错方向 ⇒ ⇒ 现场是靠人盯 up 计数才发现的。
  · 而单机 reach 告警的 reason 只写一句「VPS 专用采集配置缺失或未通过校验」⇒ ⇒
    现场分不清是**清单口径**不合约 还是**固定观察者的密钥/指纹**不对。

契约(三条, 本用例集逐条钉住):
  ① 拒收是**确定性的本地问题** ⇒ ⇒ 网络再好也不会自愈 ⇒ ⇒ 必须 crit, 不喊等于永久静默。
  ② 域级键必须**归因准确** —— 采集器拒收 ≠ 网段断电 ⇒ ⇒ 喊错方向比不喊更糟。
  ③ 降级为 info 的前提是「域级键已把这个原因说清楚了」⇒ ⇒ 归因不同的单机键不降级,
     否则真因会被藏进 info。
"""
import sys
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import collect  # noqa: E402
import drift_check  # noqa: E402

THR = {"zone_outage": {"min_down": 3, "min_ratio": 60}}


def host(hid, zone="cloud", status="active"):
    return {"id": hid, "zone": zone, "status": status, "role": "vps"}


def refused(hid):
    return {"state": "noaccess", "observation_result": "profile_invalid",
            "reason": "VPS 专用采集配置缺失或未通过校验: reach(期望 'alias', 实得 'tailnet')"}


def timeout(hid):
    return {"state": "down", "reason": f"{hid}: Operation timed out"}


class ObserverRefusalCheck(unittest.TestCase):
    """① drift_check 的 observer-refusal 检查项。"""

    def test_refusal_is_crit(self):
        state = {"hosts": {"tencent-sv": refused("tencent-sv")}}
        out = drift_check.observer_refusal_findings(state)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["kind"], "observer-refusal")
        self.assertEqual(out[0]["key"], "tencent-sv")
        self.assertEqual(out[0]["severity"], "crit")
        self.assertIn("拒收", out[0]["msg"])
        self.assertIn("不会自愈", out[0]["msg"])

    def test_reason_is_carried(self):
        """拒收的具体原因必须出现在文案里(否则还是分不清是清单还是密钥)。"""
        state = {"hosts": {"bwg3": refused("bwg3")}}
        msg = drift_check.observer_refusal_findings(state)[0]["msg"]
        self.assertIn("reach", msg)
        self.assertIn("tailnet", msg)

    def test_healthy_and_timeout_are_not_refusals(self):
        """成功采样与网络超时都不是拒收 ⇒ ⇒ 不该被这条喊。"""
        state = {"hosts": {
            "tencent-sv": {"state": "up", "observation_result": "success"},
            "hk-vm": {"state": "down", "reason": "Operation timed out"},
            "bwg2": {"state": "down"},
        }}
        self.assertEqual(drift_check.observer_refusal_findings(state), [])

    def test_unreadable_state_is_not_zero(self):
        """读不到 state.json ⇒ ⇒ 报「不可判定」, 绝不当作「没有拒收」(读不到 ≠ 没有)。"""
        out = drift_check.observer_refusal_findings({}, "OSError: no such file")
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["severity"], "warn")
        self.assertIn("不可判定", out[0]["msg"])

    def test_non_dict_entry_skipped(self):
        state = {"hosts": {"weird": "not-a-dict", "bwg3": refused("bwg3")}}
        out = drift_check.observer_refusal_findings(state)
        self.assertEqual([f["key"] for f in out], ["bwg3"])


class ZoneAttribution(unittest.TestCase):
    """② 域级键的归因: 拒收 ≠ 网络故障。"""

    def test_refusal_only_event(self):
        hosts = [host("a"), host("b"), host("c"), host("d")]
        results = [refused("a"), refused("b"), refused("c"), refused("d")]
        row = collect.zone_outages(hosts, results, THR)["cloud"]
        self.assertEqual(row["refusal_count"], 4)
        self.assertEqual(row["refused"], ["a", "b", "c", "d"])
        msg = collect.zone_outage_message("cloud", row)
        self.assertIn("被采集器拒收", msg)
        self.assertNotIn("网段断电", msg)

    def test_network_only_event_keeps_old_wording(self):
        """没有拒收时, 文案保持原口径(网段断电/出口故障)⇒ ⇒ 不影响既有判读。"""
        hosts = [host("a"), host("b"), host("c"), host("d")]
        results = [timeout("a"), timeout("b"), timeout("c"), timeout("d")]
        row = collect.zone_outages(hosts, results, THR)["cloud"]
        self.assertEqual(row["refusal_count"], 0)
        msg = collect.zone_outage_message("cloud", row)
        self.assertIn("网段断电", msg)
        self.assertNotIn("拒收", msg)

    def test_mixed_event_names_both(self):
        hosts = [host("a"), host("b"), host("c"), host("d")]
        results = [refused("a"), refused("b"), timeout("c"), timeout("d")]
        row = collect.zone_outages(hosts, results, THR)["cloud"]
        self.assertEqual(row["refusal_count"], 2)
        msg = collect.zone_outage_message("cloud", row)
        self.assertIn("2 台", msg)
        self.assertIn("拒收", msg)
        self.assertIn("网络/对端失联", msg)

    def test_partially_lost_event(self):
        """部分失联(非全灭)也带归因信息。"""
        hosts = [host("a"), host("b"), host("c"), host("d")]
        results = [{"state": "up"}, refused("b"), timeout("c"), timeout("d")]
        row = collect.zone_outages(hosts, results, THR)["cloud"]
        self.assertEqual((row["down"], row["total"], row["ratio"]), (3, 4, 75.0))
        self.assertEqual(row["refusal_count"], 1)
        self.assertEqual(row["refused"], ["b"])


class DowngradeRule(unittest.TestCase):
    """③ 降级为 info 的前提: 域级键的文案确实覆盖了本条的原因。"""

    def test_refusal_only_event_covers_refusal(self):
        row = {"down": 3, "total": 3, "ratio": 100.0, "refused": ["a", "b", "c"],
               "refusal_count": 3}
        self.assertTrue(collect.zone_covers_host(row, refused("a")))
        self.assertFalse(collect.zone_covers_host(row, timeout("d")))

    def test_network_only_event_covers_network(self):
        row = {"down": 3, "total": 3, "ratio": 100.0, "refused": [], "refusal_count": 0}
        self.assertTrue(collect.zone_covers_host(row, timeout("d")))
        self.assertFalse(collect.zone_covers_host(row, refused("a")))

    def test_mixed_event_does_not_cover_refusal(self):
        """混合事件里, 域级键只是点名了拒收那部分 ⇒ ⇒ 拒收型单机键不降级(真因不能被藏进 info)。"""
        row = {"down": 4, "total": 4, "ratio": 100.0, "refused": ["a", "b"], "refusal_count": 2}
        self.assertFalse(collect.zone_covers_host(row, refused("a")))
        self.assertTrue(collect.zone_covers_host(row, timeout("c")))

    def test_no_row_means_not_covered(self):
        self.assertFalse(collect.zone_covers_host(None, refused("a")))


class RefusalSelfDiagnosis(unittest.TestCase):
    """④ 采集器拒收时要说清是哪个字段不合约, 而不是丢一句「与观察配置不符」。"""

    VPS_HOST = {"id": "tencent-sv", "zone": "cloud", "role": "vps", "os": "linux",
                "status": "active", "reach": "alias", "ssh_alias": "tencent-sv"}

    def test_reach_mismatch_names_the_field(self):
        h = dict(self.VPS_HOST, reach="tailnet")
        with self.assertRaises(ValueError) as ctx:
            collect.load_vps_observer(Path("/nonexistent/profile.json"), h)
        msg = str(ctx.exception)
        self.assertIn("reach", msg)
        self.assertIn("alias", msg)
        self.assertIn("tailnet", msg)

    def test_ssh_alias_mismatch_names_the_field(self):
        h = dict(self.VPS_HOST, ssh_alias="cloud-vps-01")
        with self.assertRaises(ValueError) as ctx:
            collect.load_vps_observer(Path("/nonexistent/profile.json"), h)
        self.assertIn("ssh_alias", str(ctx.exception))

    def test_status_mismatch_names_the_field(self):
        h = dict(self.VPS_HOST, status="planned")
        with self.assertRaises(ValueError) as ctx:
            collect.load_vps_observer(Path("/nonexistent/profile.json"), h)
        self.assertIn("status", str(ctx.exception))

    def test_contract_ok_but_profile_missing(self):
        """契约本身没问题 ⇒ ⇒ 报错落在「配置缺失」上, 不该被误报成清单不合约。"""
        with self.assertRaises(Exception) as ctx:
            collect.load_vps_observer(Path("/nonexistent/profile.json"), dict(self.VPS_HOST))
        self.assertNotIn("与观察配置不符", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
