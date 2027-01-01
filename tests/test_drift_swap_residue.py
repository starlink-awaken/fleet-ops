"""drift_check 的 swap-residue 检查项(2026-12-10):swap 占用高位 ≠ 当前内存压力。

背景(全部实测, 非推断):
  · macOS 的 `vm.swapusage` used 测的是**已换出页的总量**, 不是当前内存压力 ——
    没有新压力时那些页不会被换回来, 于是百分比会长期停在高位。
  · 当前压力由 mem_used_pct 表达(macOS 取 memory_pressure 的 "System-wide memory free
    percentage", Linux 取 MemAvailable)—— 采集面早就有这个指标, 只是 swap 判据没用它。
  · 2026-12-10 实测中枢 4 条 swap firing: studio-01 swap 85.8% / RAM 88%(真压力);
    unit-mac-03 68.6% / RAM 35%、control-01 66.4% / RAM 53%、infer-01 66.1% / RAM 42%
    (三条都是历史换出残留, 各自 swap 还剩 1.2~1.7 GB 余量)。

⚠ 已知真阳性守卫(本用例集的第 3 条):
  2026-12-05 unit-mac-04 内核 panic 前, swap 95.4% 而 RAM 只用了 38%(swap 余量仅 47MB)
  ⇒ ⇒ 只看「RAM 是否紧张」会把已知真阳性错判成残留 ⇒ ⇒ 判据必须再加第三条
  「swap 还有余量」⇒ ⇒ swap 快满的一律不算残留。

契约: 本检查项**只报警、不抑制** collect.py 的 swap 告警(判据改动归 collect.py 那层,
由人裁决); 读不到 state / 阈值缺失 ⇒ ⇒ 报「不可判定」, 不报「一致」(读不到 ≠ 没有)。
"""
import sys
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import drift_check  # noqa: E402

THR = {
    "swap_used_pct": {"warn": 60, "crit": 90},
    # ⚠ 2026-12-11(台账 §0.92): 判据组扩到四条(③ 的下限 1024⇒256, 新增 panic 现场两条护栏)。
    "swap_residue": {"pressure_pct": 80, "min_headroom_mb": 1024,
                     "segments_alarm_pct": 80, "compressed_alarm_pct": 20},
}


def state_of(**hosts):
    return {"hosts": dict(hosts)}


class SwapResidue(unittest.TestCase):
    def findings(self, state, thr=None, err=None):
        return drift_check.swap_residue_findings(state, thr if thr is not None else THR, err)

    # ── 基本判定 ──────────────────────────────────────────────────────────────
    def test_residue_detected(self):
        """swap 高位 + RAM 宽裕 + 还有余量 ⇒ ⇒ 判成低紧迫度的历史换出残留。"""
        f = self.findings(state_of(a={"swap_used_pct": 68.6, "mem_used_pct": 35.0,
                                       "swap_free_mb": 1285.0}))
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["kind"], "swap-residue")
        self.assertEqual(f[0]["key"], "a")
        # info: 元信息, 不是舰队故障 ⇒ ⇒ 不占告警位、不推送(与既有 drift 观察项同族)
        self.assertEqual(f[0]["severity"], "info")
        self.assertIn("68.6", f[0]["msg"])
        self.assertIn("35", f[0]["msg"])
        self.assertIn("1285", f[0]["msg"])
        self.assertIn("历史换出残留", f[0]["msg"])

    def test_current_pressure_is_not_residue(self):
        """当前 RAM 紧张 ⇒ ⇒ 不是残留(collect.py 的 swap 告警是对的)。"""
        f = self.findings(state_of(a={"swap_used_pct": 85.8, "mem_used_pct": 88.0,
                                       "swap_free_mb": 1020.0}))
        self.assertEqual(f, [])

    def test_tight_headroom_is_not_residue(self):
        """⚠ 已知真阳性守卫: swap 快满 ⇒ ⇒ 一律不算残留(2026-12-05 unit-mac-04 崩溃前兆)。"""
        f = self.findings(state_of(a={"swap_used_pct": 95.4, "mem_used_pct": 38.0,
                                       "swap_free_mb": 47.0}))
        self.assertEqual(f, [])

    def test_below_warn_is_ignored(self):
        """swap 没到 warn 线 ⇒ ⇒ 不进这个检查项。"""
        f = self.findings(state_of(a={"swap_used_pct": 12.0, "mem_used_pct": 20.0,
                                       "swap_free_mb": 900.0}))
        self.assertEqual(f, [])

    def test_never_claims_suppression(self):
        """纪律: 这条检查项只报警, 不抑制 collect.py 的告警 ⇒ ⇒ 文案必须写明。"""
        f = self.findings(state_of(a={"swap_used_pct": 68.6, "mem_used_pct": 35.0,
                                       "swap_free_mb": 1285.0}))
        self.assertTrue(f)
        self.assertIn("不据此抑制", f[0]["msg"])

    # ── 读不到 ≠ 没有 ─────────────────────────────────────────────────────────
    def test_missing_mem_is_not_skipped(self):
        """缺 mem_used_pct ⇒ ⇒ 报「不可判定」, 不许静默跳过。"""
        f = self.findings(state_of(a={"swap_used_pct": 68.6, "swap_free_mb": 1285.0}))
        self.assertEqual(len(f), 1)
        self.assertIn("mem_used_pct 缺失", f[0]["msg"])
        self.assertIn("读不到 ≠ 没有", f[0]["msg"])

    def test_missing_headroom_is_not_skipped(self):
        """缺 swap_free_mb ⇒ ⇒ 报「不可判定」(余量未知就不能说它是残留)。"""
        f = self.findings(state_of(a={"swap_used_pct": 68.6, "mem_used_pct": 35.0}))
        self.assertEqual(len(f), 1)
        self.assertIn("swap_free_mb 缺失", f[0]["msg"])

    def test_state_read_error_is_reported(self):
        """state.json 读不到 ⇒ ⇒ 报「不可判定」, 不报「一致」。"""
        f = self.findings({}, err="OSError: boom")
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["key"], "state")
        self.assertIn("读不到", f[0]["msg"])

    def test_state_without_hosts_is_reported(self):
        f = self.findings({"ts": 1.0})
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["key"], "state")
        self.assertIn("hosts", f[0]["msg"])

    def test_missing_threshold_group_is_reported(self):
        """判据组缺失 ⇒ ⇒ 报「不可判定」, 不许用默认值蒙过去。"""
        f = self.findings(state_of(a={"swap_used_pct": 68.6, "mem_used_pct": 35.0,
                                       "swap_free_mb": 1285.0}), thr={"swap_used_pct": {"warn": 60}})
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["key"], "thresholds")
        self.assertIn("swap_residue", f[0]["msg"])

    def test_missing_swap_warn_is_reported(self):
        f = self.findings(state_of(a={"swap_used_pct": 68.6, "mem_used_pct": 35.0,
                                       "swap_free_mb": 1285.0}),
                          thr={"swap_residue": {"pressure_pct": 80, "min_headroom_mb": 1024,
                                                "segments_alarm_pct": 80,
                                                "compressed_alarm_pct": 20}})
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["key"], "thresholds")

    def test_incomplete_criterion_group_is_reported(self):
        """⚠ 2026-12-11(台账 §0.92): 判据组缺任何一条 ⇒ ⇒ 报「不可判定」, 不许用默认值蒙过去。"""
        f = self.findings(state_of(a={"swap_used_pct": 68.6, "mem_used_pct": 35.0,
                                       "swap_free_mb": 1285.0}),
                          thr={"swap_used_pct": {"warn": 60, "crit": 90},
                               "swap_residue": {"pressure_pct": 80, "min_headroom_mb": 1024}})
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["key"], "thresholds")
        self.assertIn("segments_alarm_pct", f[0]["msg"])
        self.assertIn("compressed_alarm_pct", f[0]["msg"])

    def test_boolean_is_not_a_number(self):
        """bool 是 int 的子类 ⇒ True 不能当 1.0 用(否则 mem=True 会被判成「没有压力」)。"""
        f = self.findings(state_of(a={"swap_used_pct": 68.6, "mem_used_pct": True,
                                       "swap_free_mb": 1285.0}))
        self.assertEqual(len(f), 1)
        self.assertIn("mem_used_pct 缺失", f[0]["msg"])

    # ── 实测现场回归(2026-12-10 中枢真值) ────────────────────────────────────
    def test_measured_fleet_snapshot(self):
        """中枢 4 条 swap firing 的实测值 ⇒ ⇒ 3 条残留 + 1 条真压力, 一条不多一条不少。"""
        state = state_of(
            studio_01={"swap_used_pct": 85.8, "mem_used_pct": 88.0, "swap_free_mb": 1020.0},
            unit_mac_03={"swap_used_pct": 68.6, "mem_used_pct": 35.0, "swap_free_mb": 1285.0},
            control_01={"swap_used_pct": 66.4, "mem_used_pct": 53.0, "swap_free_mb": 1721.0},
            infer_01={"swap_used_pct": 66.1, "mem_used_pct": 42.0, "swap_free_mb": 1389.0},
            bot_01={"swap_used_pct": 0.0, "mem_used_pct": 3.4},
            nas_01={"swap_used_pct": 0.8, "mem_used_pct": 31.4, "swap_free_mb": 7882.0},
        )
        f = self.findings(state)
        self.assertEqual(sorted(x["key"] for x in f),
                         ["control_01", "infer_01", "unit_mac_03"])
        cov = drift_check.swap_residue_coverage(state, THR)
        self.assertEqual(cov["hosts_total"], 6)
        self.assertEqual(cov["with_swap"], 6)
        self.assertEqual(cov["swap_high"], 4)
        self.assertEqual(cov["judged"], 4)
        self.assertEqual(cov["residue"], 3)
        self.assertEqual(cov["pressure"], 1)
        self.assertEqual(cov["tight"], 0)
        self.assertEqual(cov["unknown"], 0)

    def test_coverage_counts_unknown(self):
        """不可判定的机器要单独计数(报部分覆盖的数必须同时报覆盖率)。"""
        state = state_of(a={"swap_used_pct": 68.6, "swap_free_mb": 1285.0},
                         b={"swap_used_pct": 68.6, "mem_used_pct": 35.0, "swap_free_mb": 1285.0})
        cov = drift_check.swap_residue_coverage(state, THR)
        self.assertEqual(cov["swap_high"], 2)
        self.assertEqual(cov["judged"], 1)
        self.assertEqual(cov["unknown"], 1)
        self.assertEqual(cov["residue"], 1)


class SwapResidueThresholdsLive(unittest.TestCase):
    """仓内 config/thresholds.toml 的判据组必须真的存在且是数字(否则线上永远「不可判定」)。"""

    def test_live_thresholds_have_the_group(self):
        raw = drift_check.load_toml(drift_check.CONFIG / "thresholds.toml")
        cfg = raw.get("swap_residue")
        self.assertIsInstance(cfg, dict)
        for key in ("pressure_pct", "min_headroom_mb", "segments_alarm_pct", "compressed_alarm_pct"):
            self.assertIsInstance(cfg.get(key), (int, float))
            self.assertNotIsInstance(cfg.get(key), bool)
        self.assertGreater(cfg["pressure_pct"], 0)
        self.assertGreater(cfg["min_headroom_mb"], 0)
        self.assertGreater(cfg["segments_alarm_pct"], 0)
        self.assertGreater(cfg["compressed_alarm_pct"], 0)

    def test_live_group_is_inert_for_collector(self):
        """本组没有 warn/crit ⇒ ⇒ 采集器(breaches)与面板(flatten)都看不见它 ⇒ ⇒ 零告警面影响。"""
        raw = drift_check.load_toml(drift_check.CONFIG / "thresholds.toml")
        self.assertNotIn("warn", raw.get("swap_residue", {}))
        self.assertNotIn("crit", raw.get("swap_residue", {}))
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "hawkui"))
        import thresholds as hawkui_thresholds  # noqa: E402
        rules = hawkui_thresholds.flatten(raw)
        self.assertNotIn("swap_residue", {r["metric"] for r in rules})


if __name__ == "__main__":
    unittest.main()
