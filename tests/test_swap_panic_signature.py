"""swap 残留判据重锚到「崩溃现场」(2026-12-11, 台账 §0.92)。

背景(全部实测, 非推断):
  · 2026-12-05 unit-mac-04 内核 panic 的日志把崩溃现场写成了两个**可实测的百分比**:
      "Compressor Info: 21% of compressed pages limit (OK) and 100% of segments limit (BAD)
       with 100 swapfiles and LOW swap space"
    ⇒⇒ 这两个百分比就是 vm.compressor.pages_compressed / pages_compressed_limit 与
      vm.compressor.segment.total / segment.limit ⇒⇒ **崩溃现场可以被现场读数复现**。
  · 旧判据只靠两个字节数守门(mem_used_pct < 80% 与 swap_free_mb ≥ 1024MB)⇒⇒ 两个毛病:
      ① 把 47MB↔1024MB 整片区间判成「空间真挤」—— 那片区间**一个证据都没有**
         (崩溃样本只有 1 个, 余量 47MB);
      ② studio-01 的余量 913MB 与 unit-mac-03 的 1043MB 只差 138MB 却分属两侧,
         没有任何物理含义。
  · 2026-12-11 21:3x 机队实测: 崩溃现场那台机(segments 100% / compressed 21-25%)的
    **两个百分比**在现网全部离得很远(segments 最高 30.29%, compressed 最高 8.96%)。

本用例集钉死三件事:
  ① 崩溃现场回放 ⇒ ⇒ 必须仍是 crit, 不许被降级;
  ② panic 现场护栏 ⇒ ⇒ segments / compressed 到了崩溃那个比值 ⇒ ⇒ 一律当真风险;
  ③ 机队真值回放 ⇒ ⇒ 判定结果必须与现场事实一致。
"""
import sys
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import collect  # noqa: E402
import drift_check  # noqa: E402
import fleetlib  # noqa: E402

THR = {
    "swap_used_pct": {"warn": 60, "crit": 90},
    "swap_residue": {"pressure_pct": 80, "min_headroom_mb": 1024,
                     "segments_alarm_pct": 80, "compressed_alarm_pct": 20},
}

# ⚠ 崩溃现场回放(2026-12-05 unit-mac-04 内核 panic 的真值):
#   swap 95.4% / RAM 只用 38% / swap 余量仅 47MB
#   ⇒ panic 日志: compressor segments 100% of limit (BAD) + compressed pages 21-25%
PANIC_SCENE = {
    "swap_used_pct": 95.4,
    "mem_used_pct": 38.0,
    "swap_free_mb": 47.0,
    "panic_sig": "darwin",
    "compressor_seg_pct": 100.0,
    "compressor_pages_pct": 21.0,
}


def verdict(metrics, thr=None):
    return collect.breaches(metrics, thr if thr is not None else THR)


class PanicSceneReplay(unittest.TestCase):
    """① 崩溃现场回放 —— 这条永远不能被降级。"""

    def test_panic_scene_stays_crit(self):
        out = verdict(PANIC_SCENE)
        sev, msg = out["swap"]
        self.assertEqual(sev, "crit")
        # ⚠ 只查「历史换出残留」这个**降级**短语 —— 文案里的「不当残留」是解释, 不是降级。
        self.assertNotIn("历史换出残留", msg)

    def test_panic_scene_without_the_new_gauges_still_stays_crit(self):
        """⚠ 现场读数缺失时也不能降级(读不到 ≠ 没有)⇒ ⇒ 余量 47MB 这条老守卫仍要挡住。"""
        out = verdict({"swap_used_pct": 95.4, "mem_used_pct": 38.0, "swap_free_mb": 47.0})
        sev, _ = out["swap"]
        self.assertEqual(sev, "crit")

    def test_panic_scene_message_names_the_signature(self):
        """文案必须点明「为什么不当残留」⇒ ⇒ 否则读的人只知道有个 crit, 不知道为什么。"""
        _, msg = verdict(PANIC_SCENE)["swap"]
        self.assertIn("compressor segments 100%", msg)
        self.assertIn("崩溃现场", msg)

    def test_tight_headroom_alone_keeps_crit(self):
        """只靠余量这条也够: 47MB < 256MB ⇒ ⇒ 一律当真风险。"""
        out = verdict({"swap_used_pct": 95.4, "mem_used_pct": 38.0, "swap_free_mb": 47.0,
                       "panic_sig": "darwin", "compressor_seg_pct": 30.0,
                       "compressor_pages_pct": 8.0})
        sev, _ = out["swap"]
        self.assertEqual(sev, "crit")


class PanicSignatureGuards(unittest.TestCase):
    """② 两条 panic 现场护栏。"""

    def test_segments_at_the_crash_ratio_is_not_residue(self):
        """segments 到 100%(崩溃现场)⇒ ⇒ 一律当真风险。"""
        out = verdict({"swap_used_pct": 93.0, "mem_used_pct": 30.0, "swap_free_mb": 1500.0,
                       "panic_sig": "darwin", "compressor_seg_pct": 100.0,
                       "compressor_pages_pct": 12.0})
        sev, msg = out["swap"]
        self.assertEqual(sev, "crit")
        self.assertIn("崩溃现场", msg)

    def test_segments_just_under_the_alarm_is_residue(self):
        """刚好低于护栏线 ⇒ ⇒ 仍判残留(护栏是硬边界, 不是模糊判断)。"""
        out = verdict({"swap_used_pct": 93.0, "mem_used_pct": 30.0, "swap_free_mb": 1500.0,
                       "panic_sig": "darwin", "compressor_seg_pct": 79.99,
                       "compressor_pages_pct": 12.0})
        sev, _ = out["swap"]
        self.assertEqual(sev, "info")

    def test_compressed_pages_at_the_crash_ratio_is_not_residue(self):
        """compressed pages 到 20%(崩溃现场是 21-25%)⇒ ⇒ 一律当真风险。"""
        out = verdict({"swap_used_pct": 93.0, "mem_used_pct": 30.0, "swap_free_mb": 1500.0,
                       "panic_sig": "darwin", "compressor_seg_pct": 40.0,
                       "compressor_pages_pct": 21.0})
        sev, _ = out["swap"]
        self.assertEqual(sev, "crit")

    def test_platform_marker_present_but_gauges_missing_is_not_residue(self):
        """⚠ 平台适用(macOS)但读不到 ⇒ ⇒ **不可判定** ⇒ ⇒ 不降级(读不到 ≠ 没有)。"""
        out = verdict({"swap_used_pct": 93.0, "mem_used_pct": 30.0, "swap_free_mb": 1500.0,
                       "panic_sig": "darwin"})
        sev, _ = out["swap"]
        self.assertEqual(sev, "crit")

    def test_platform_not_applicable_skips_the_guard(self):
        """⚠ Linux 根本没有 compressor ⇒⇒ 该护栏**不适用**(不是"读不到")⇒⇒ 不拦残留。"""
        out = verdict({"swap_used_pct": 93.0, "mem_used_pct": 30.0, "swap_free_mb": 1500.0})
        sev, _ = out["swap"]
        self.assertEqual(sev, "info")

    def test_incomplete_threshold_group_keeps_severity(self):
        """阈值组不完整 ⇒ ⇒ 不可判定 ⇒ ⇒ 不降级(不许用默认值蒙过去)。"""
        thr = {"swap_used_pct": {"warn": 60, "crit": 90},
               "swap_residue": {"pressure_pct": 80, "min_headroom_mb": 1024}}
        out = verdict({"swap_used_pct": 93.0, "mem_used_pct": 30.0, "swap_free_mb": 1500.0}, thr)
        sev, _ = out["swap"]
        self.assertEqual(sev, "crit")


class FleetRealityReplay(unittest.TestCase):
    """③ 机队真值回放(2026-12-11 21:3x 实测)⇒ ⇒ 判定必须与现场事实一致。

    现场事实: 崩溃现场那台机的两个百分比, 现网最接近的也差 3 倍以上 ⇒⇒
    那些 crit 都是「历史换出残留」, 不是当前内存压力。
    """

    #: host → (swap%, mem%, swap_free_mb, segments%, compressed%, 期望 severity)
    FLEET = {
        # 停掉两个 25GB 引擎后的 studio-01: 79% 内存空闲 / 37.8GB 原始空闲页 / 无 thrashing
        # ⚠ 余量 913MB < 1024 ⇒⇒ **字节下限这条老守卫仍然把它挡住** ⇒⇒ 这是**刻意**的:
        #   调低下限会连 unit-mac-04 一起放过(它有活的 oMLX 装载风险)⇒⇒ 不动它。
        #   ⚠ 而且这条 alert 已经在 2026-12-11 21:40 **物理消失**了 —— 引擎停掉后 macOS
        #   把 8.3GB swap 全部换回并释放了 swapfile(实测 total=0)⇒⇒ 不是判据放过了它。
        "studio-01": (90.1, 21.0, 913.0, 17.01, 4.47, "crit"),
        # 崩溃过的那台机: 现在离崩溃现场还差 3 倍以上, 但余量 533MB ⇒⇒ 继续保留 crit
        #   (宁可留一条吵的 crit, 不许静默一个可能的前兆)⇒⇒ 且它的 oMLX 风险另有告警在盯。
        "unit-mac-04": (91.3, 36.0, 533.0, 30.29, 7.86, "crit"),
        # MBP(探针超时那台): 90% 内存空闲 ⇒⇒ 探针修好后指标回来 ⇒⇒ 它判残留
        #   ⇒⇒ 那条挂在**陈旧读数**上的 crit 随之消失。
        "infer-01": (93.9, 10.0, 1428.0, 16.94, 8.63, "info"),
        "unit-mac-03": (74.5, 35.0, 1043.0, 4.32, 1.06, "info"),
        "control-01": (66.1, 53.0, 1737.0, 18.90, 8.96, "info"),
    }

    def metrics(self, host):
        swap, mem, free, seg, comp, _ = self.FLEET[host]
        return {"swap_used_pct": swap, "mem_used_pct": mem, "swap_free_mb": free,
                "panic_sig": "darwin", "compressor_seg_pct": seg,
                "compressor_pages_pct": comp}

    def test_fleet_verdicts_match_reality(self):
        for host, (_s, _m, _f, _sg, _cp, want) in self.FLEET.items():
            with self.subTest(host=host):
                out = verdict(self.metrics(host))
                sev, _msg = out["swap"]
                self.assertEqual(sev, want)

    def test_the_stale_reading_host_becomes_residue(self):
        """★ infer-01(探针超时那台): 指标回来后它判残留 ⇒⇒ 挂在陈旧读数上的 crit 消失。"""
        out = verdict(self.metrics("infer-01"))
        sev, msg = out["swap"]
        self.assertEqual(sev, "info")
        self.assertIn("历史换出残留", msg)

    def test_hard_evidence_hosts_keep_their_crit(self):
        """⚠ 字节下限这条守卫**不许**被放松: 崩过的那台与 studio-01 都保留 crit。"""
        for host in ("studio-01", "unit-mac-04"):
            with self.subTest(host=host):
                out = verdict(self.metrics(host))
                self.assertEqual(out["swap"][0], "crit")

    def test_ram_pressure_still_wins_over_the_new_guards(self):
        """⚠ 最关键的一条: 真正的内存压力**必须**仍然判 crit(新护栏不许吞掉真风险)。"""
        out = verdict({"swap_used_pct": 91.3, "mem_used_pct": 88.0, "swap_free_mb": 533.0,
                       "panic_sig": "darwin", "compressor_seg_pct": 30.29,
                       "compressor_pages_pct": 7.86})
        sev, _ = out["swap"]
        self.assertEqual(sev, "crit")


class SameCriterionOnBothSides(unittest.TestCase):
    """⚠ 判定侧(collect.py)与检测侧(drift_check.py)必须**永远同口径**。"""

    def test_both_sides_agree_on_every_fleet_host(self):
        for host in FleetRealityReplay.FLEET:
            with self.subTest(host=host):
                m = FleetRealityReplay().metrics(host)
                assess = fleetlib.swap_residue_assessment(m, THR)
                state = {"hosts": {host: m}}
                cov = drift_check.swap_residue_coverage(state, THR)
                # 检测侧数出来的「残留台数」必须与判定侧的结论一致 ⇒⇒ 两边不可能分叉。
                self.assertEqual(cov["residue"], 1 if assess["residue"] else 0)

    def test_both_sides_agree_on_the_panic_scene(self):
        assess = fleetlib.swap_residue_assessment(PANIC_SCENE, THR)
        self.assertFalse(assess["residue"])
        cov = drift_check.swap_residue_coverage({"hosts": {"x": PANIC_SCENE}}, THR)
        self.assertEqual(cov["residue"], 0)
        # ⚠ panic 现场 ⇒⇒ 检测侧要**说出来**(它是真风险, 不是残留)⇒⇒ 观察项不能是空的。
        findings = drift_check.swap_residue_findings({"hosts": {"x": PANIC_SCENE}}, THR)
        self.assertTrue(findings)
        self.assertIn("真风险", findings[0]["msg"])


class LiveConfigMatchesTheContract(unittest.TestCase):
    """仓内真源(config/thresholds.toml)必须与本用例集的契约一致。"""

    def test_live_group(self):
        raw = collect.load_toml(collect.CONFIG / "thresholds.toml")
        group = raw.get("swap_residue")
        self.assertEqual(group.get("pressure_pct"), THR["swap_residue"]["pressure_pct"])
        self.assertEqual(group.get("min_headroom_mb"), THR["swap_residue"]["min_headroom_mb"])
        self.assertEqual(group.get("segments_alarm_pct"), THR["swap_residue"]["segments_alarm_pct"])
        self.assertEqual(group.get("compressed_alarm_pct"), THR["swap_residue"]["compressed_alarm_pct"])

    def test_panic_anchors_are_recorded_where_they_are_used(self):
        """⚠ 阈值必须**低于**崩溃现场的那个比值 ⇒⇒ 否则护栏形同虚设。"""
        group = collect.load_toml(collect.CONFIG / "thresholds.toml")["swap_residue"]
        self.assertLess(group["segments_alarm_pct"], 100)      # 崩溃现场是 100%
        self.assertLess(group["compressed_alarm_pct"], 21)     # 崩溃现场是 21-25%
        self.assertGreater(group["min_headroom_mb"], 47)        # 崩溃现场余量是 47MB


if __name__ == "__main__":
    unittest.main()
