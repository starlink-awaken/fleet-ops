"""机侧 oMLX 内存上限漂移的告警(2026-12-10, 台账 §0.58 / W7-F21)。

事实基础(全部实测):
  · 仓内 README / run-resident.sh / omlx-autostart 都写着「机侧
    `memory_guard_custom_ceiling_gb=80`」⇒⇒ 但 2026-12-10 实测线上是
    **0.0 + `memory_guard_tier=balanced`**;
  · 顺着 `~/.omlx/settings.json` 的备份链看:
    `settings.json.pre-model-root-20261206T091429` = custom / **80.0**,
    两分钟后的 `…-retry-20261206T091604` = balanced / **0.0**,
    此后直到今天都是 balanced / 0.0 ⇒⇒ **2026-12-06 09:16 被 app 重启重写回默认**,
    此后四天**没人知道** ⇒⇒ 机侧那道「兜底驱逐」一直是**关着的**;
  · 兜底关着的时候, 加载预算守卫是**唯一**的防线 ⇒⇒ 而它的口径(声明权重)
    与机侧(总占用)对不上: 实测占用比 **1.70**(32 GB 声明权重 = 54.3 GB phys_footprint)
    ⇒⇒ 旧的 72 GB 权重预算 ⇒⇒ 预测总占用 122 GB ⇒⇒ 顶穿 128 GB 机器的兜底线。

⇒ ⇒ 所以这一档不是「阈值」而是「期望值」: 探针读不到 ⇒ ⇒ 不判(读不到 ≠ 没有);
  读到了但不是 80 ⇒ ⇒ 报漂移。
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

THR = {"omlx_machine_ceiling_gb": {"expect": 80.0}}


def verdict(metrics, thr=None):
    return collect.breaches(metrics, THR if thr is None else thr)


class OmlxCeilingVerdict(unittest.TestCase):
    def test_matching_ceiling_is_silent(self):
        out = verdict({"omlx_machine_ceiling_gb": 80.0})
        self.assertIsNone(out.get("omlx_ceiling"))

    def test_zero_ceiling_is_reported_as_the_guard_layer_being_off(self):
        """⚠ 0.0 = 没设自定义上限 ⇒⇒ 机侧兜底层是**关着的**⇒⇒ 文案必须说清这一层。"""
        out = verdict({"omlx_machine_ceiling_gb": 0.0})
        self.assertIsNotNone(out.get("omlx_ceiling"))
        sev, msg = out["omlx_ceiling"]
        self.assertEqual(sev, "warn")
        self.assertIn("兜底", msg)
        self.assertIn("80", msg)

    def test_other_value_is_reported_as_mismatch(self):
        out = verdict({"omlx_machine_ceiling_gb": 96.0})
        self.assertIsNotNone(out.get("omlx_ceiling"))
        _, msg = out["omlx_ceiling"]
        self.assertIn("96", msg)
        self.assertIn("80", msg)

    def test_missing_key_is_not_a_finding(self):
        """⚠ 探针**读不到** ⇒ ⇒ 不报(读不到 ≠ 没有)⇒⇒ 别的机器上没有这个键是正常的。"""
        out = verdict({"omlx_loaded_gb": 32})
        self.assertIsNone(out.get("omlx_ceiling"))

    def test_no_expect_configured_means_no_judgement(self):
        """⚠ 期望值没配 ⇒ ⇒ 不判 ⇒⇒ 绝不瞎报。"""
        out = verdict({"omlx_machine_ceiling_gb": 0.0}, thr={})
        self.assertIsNone(out.get("omlx_ceiling"))

    def test_non_numeric_value_is_reported_as_undeterminable(self):
        out = verdict({"omlx_machine_ceiling_gb": "很大"})
        self.assertIsNotNone(out.get("omlx_ceiling"))
        _, msg = out["omlx_ceiling"]
        self.assertIn("判不了", msg)


class ThresholdFileContract(unittest.TestCase):
    """thresholds.toml 必须真的声明了那个期望值(不许代码里写死一份)。"""

    def test_thresholds_declares_the_expected_ceiling(self):
        import tomllib
        raw = tomllib.loads((ROOT / "config" / "thresholds.toml").read_text(encoding="utf-8"))
        expect = (raw.get("omlx_machine_ceiling_gb") or {}).get("expect")
        self.assertEqual(expect, 80.0,
                         "thresholds.toml 的 [omlx_machine_ceiling_gb].expect 必须与机侧声明一致")

    def test_loaded_gb_thresholds_match_the_recalibrated_budget(self):
        """⚠ 权重告警线必须跟着预算一起收窄 ⇒⇒ 42 GB 预算 ⇒⇒ warn 35 / crit 41。"""
        import tomllib
        raw = tomllib.loads((ROOT / "config" / "thresholds.toml").read_text(encoding="utf-8"))
        section = raw.get("omlx_loaded_gb") or {}
        self.assertEqual(section.get("warn"), 35)
        self.assertEqual(section.get("crit"), 41)


if __name__ == "__main__":
    unittest.main()
