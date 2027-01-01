"""swap 告警的判据侧改造(2026-12-10, 台账 §0.35): 三条件合取 ⇒ ⇒ 降级不抑制。

事实基础: macOS 的 `vm.swapusage` used 测的是**已换出页的总量**, 不是当前内存压力 ——
没有新压力时那些页不会被换回来 ⇒ ⇒ 百分比长期停在高位 ⇒ ⇒ 实测中枢 4 条 swap firing
里 3 条是「历史换出残留」(studio-01 那条是真压力)。

⇒ ⇒ 判据 = swap 高位 **且** 当前 RAM 宽裕 **且** swap 还有余量; 三条全成立 ⇒ ⇒
severity 降为 info(键仍在、不抑制、info 不进 SwiftBar 告警位)。

⚠ 已知真阳性守卫: 2026-12-05 unit-mac-04 内核 panic 前 swap 95.4% 而 RAM 只用 38%
(swap 余量仅 47MB) ⇒ ⇒ **余量不足 ⇒ ⇒ 一律不当残留** ⇒ ⇒ 保持 crit。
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

THR = {
    "swap_used_pct": {"warn": 60, "crit": 90},
    # ⚠ 2026-12-11(台账 §0.92): 判据组扩到四条 —— ③ 的下限收到 256(锚点: 崩溃现场 47MB),
    #   并新增④「compressor 没到崩溃现场那个比值」(只有 macOS 有 ⇒ 用 panic_sig 标记声明适用性)。
    "swap_residue": {"pressure_pct": 80, "min_headroom_mb": 1024,
                     "segments_alarm_pct": 80, "compressed_alarm_pct": 20},
}


def verdict(metrics, thr=None):
    return collect.breaches(metrics, thr if thr is not None else THR)


class SwapCriteria(unittest.TestCase):
    def test_residue_is_downgraded_to_info(self):
        """swap 66.4% + RAM 52% + 余量 1721MB ⇒ ⇒ 残留 ⇒ ⇒ 降为 info。"""
        out = verdict({"swap_used_pct": 66.4, "mem_used_pct": 52.0, "swap_free_mb": 1721.0})
        sev, msg = out["swap"]
        self.assertEqual(sev, "info")
        self.assertIn("历史换出残留", msg)
        self.assertIn("当前内存 52%", msg)
        self.assertIn("1721", msg)

    def test_known_true_positive_is_not_downgraded(self):
        """★ 守卫: unit-mac-04 崩溃前兆(swap 95.4% / RAM 38% / 余量 47MB)⇒ ⇒ 保持 crit。"""
        out = verdict({"swap_used_pct": 95.4, "mem_used_pct": 38.0, "swap_free_mb": 47.0})
        sev, msg = out["swap"]
        self.assertEqual(sev, "crit")
        self.assertNotIn("残留", msg)

    def test_current_pressure_keeps_warn(self):
        """studio-01 那样(RAM 88%)⇒ ⇒ 不是残留 ⇒ ⇒ 保持 warn。"""
        out = verdict({"swap_used_pct": 85.8, "mem_used_pct": 88.0, "swap_free_mb": 1020.0})
        sev, _ = out["swap"]
        self.assertEqual(sev, "warn")

    def test_below_threshold_is_none(self):
        out = verdict({"swap_used_pct": 12.0, "mem_used_pct": 20.0, "swap_free_mb": 900.0})
        self.assertIsNone(out["swap"])

    def test_missing_context_keeps_severity(self):
        """缺 mem 或缺余量 ⇒ ⇒ 不可判定 ⇒ ⇒ **不降级**(读不到 ≠ 没有)。"""
        out = verdict({"swap_used_pct": 66.4, "swap_free_mb": 1721.0})
        sev, _ = out["swap"]
        self.assertEqual(sev, "warn")
        out = verdict({"swap_used_pct": 66.4, "mem_used_pct": 52.0})
        sev, _ = out["swap"]
        self.assertEqual(sev, "warn")

    def test_missing_threshold_group_keeps_severity(self):
        """[swap_residue] 组缺失 ⇒ ⇒ 不降级(不许用默认值蒙过去)。"""
        out = verdict({"swap_used_pct": 66.4, "mem_used_pct": 52.0, "swap_free_mb": 1721.0},
                      thr={"swap_used_pct": {"warn": 60, "crit": 90}})
        sev, _ = out["swap"]
        self.assertEqual(sev, "warn")

    def test_message_keeps_threshold_notation(self):
        """文案口径与旧版一致(>= 阈值), 面板与日报才不会打架。"""
        out = verdict({"swap_used_pct": 95.4, "mem_used_pct": 38.0, "swap_free_mb": 47.0})
        _, msg = out["swap"]
        self.assertIn(">= 90", msg)
        self.assertIn("swap_used_pct=95.4%", msg)

    def test_swap_absent_is_not_reported(self):
        """没有 swap 指标 ⇒ ⇒ 不出这个键(与旧行为一致)。"""
        out = verdict({"mem_used_pct": 10.0})
        self.assertNotIn("swap", out)

    def test_check_name_is_still_swap(self):
        """告警键不许变(host/swap)⇒ ⇒ 否则历史告警无法 resolve。"""
        out = verdict({"swap_used_pct": 66.4, "mem_used_pct": 52.0, "swap_free_mb": 1721.0})
        self.assertIn("swap", out)


class SwapResidueGroupIsShared(unittest.TestCase):
    def test_thresholds_toml_has_the_group(self):
        """判据组在仓内真源里(与 drift_check 的同名检查共用同一组)。"""
        raw = collect.load_toml(collect.CONFIG / "thresholds.toml")
        group = raw.get("swap_residue")
        self.assertIsInstance(group, dict)
        self.assertEqual(group.get("pressure_pct"), 80)
        # ⚠ 2026-12-11(台账 §0.92): 下限**刻意保持 1024 不动** —— 它锚在 2026-12-05
        #   崩溃现场的余量(47MB);47MB↔1024MB 这整片区间没有证据, 而误判成残留的
        #   代价是漏掉真阳性 ⇒⇒ 代价不对称 ⇒⇒ 不动它(只新增两条更严的护栏)。
        self.assertEqual(group.get("min_headroom_mb"), 1024)
        # 新增的两条 panic 现场护栏: 锚点是 panic 日志里的 "100% of segments limit (BAD)"
        # 与 "21%/25% of compressed pages limit" ⇒⇒ 阈值必须真的在(thresholds.toml 是真源)。
        self.assertEqual(group.get("segments_alarm_pct"), 80)
        self.assertEqual(group.get("compressed_alarm_pct"), 20)
        # 没有 warn/crit ⇒ ⇒ 采集器的通用阈值表与面板的规则表都看不见它
        self.assertNotIn("warn", group)
        self.assertNotIn("crit", group)


if __name__ == "__main__":
    unittest.main()
