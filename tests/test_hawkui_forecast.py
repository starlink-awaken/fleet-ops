"""容量预测( hawkui/forecast.py )的离线合同。

护的是这几条最容易回归的语义:
  1. 样本不足就不给数 —— 宁可显示"样本不足", 也不给假的外推;
  2. 触顶线是外部传入的(真源 thresholds.toml), 模块自己不知道阈值;
  3. 趋势转折(前后半段斜率变号)不给触顶时间;
  4. 输出必须能被人读懂(中文一行话), 且标出"外推"。
"""
import unittest

from hawkui.forecast import (
    MIN_SAMPLES, MIN_SPAN_SECONDS, clean_samples, forecast, format_eta, least_squares,
)

T0 = 1_700_000_000.0
HOUR = 3600.0


def series(n, start, step, period=HOUR, base=T0):
    return [(base + i * period, start + i * step) for i in range(n)]


class CleanSamples(unittest.TestCase):
    def test_drops_invalid_and_dedups_timestamp(self):
        pts = clean_samples([(T0, 10), (T0, 20), ("x", 1), (T0 + 1, "y"),
                             (T0 + 2, True), (T0 + 3, 30.5)])
        self.assertEqual(pts, [(T0, 20.0), (T0 + 3, 30.5)])

    def test_sorted_by_time(self):
        pts = clean_samples([(T0 + 10, 2), (T0, 1)])
        self.assertEqual([p[0] for p in pts], [T0, T0 + 10])


class LeastSquares(unittest.TestCase):
    def test_slope_per_day(self):
        # 每小时 +2% ⇒ 每天 +48%
        fit = least_squares(series(8, 10, 2))
        self.assertAlmostEqual(fit["slope_per_day"], 48.0, places=6)
        self.assertEqual(fit["n"], 8)

    def test_insufficient_points(self):
        self.assertIsNone(least_squares([(T0, 1)]))
        self.assertIsNone(least_squares([(T0, 1), (T0, 2)]))


class ForecastGate(unittest.TestCase):
    def test_too_few_samples(self):
        r = forecast(series(3, 10, 1), 80, now=T0)
        self.assertEqual(r["status"], "insufficient")
        self.assertIn("样本不足", r["note"])
        self.assertIsNone(r["eta_days"])

    def test_span_too_short(self):
        r = forecast(series(10, 10, 1, period=600), 80, now=T0)
        self.assertEqual(r["status"], "insufficient")
        self.assertIn("跨度不足", r["note"])
        self.assertIsNone(r["eta_days"])

    def test_no_threshold(self):
        r = forecast(series(10, 10, 1), None, now=T0)
        self.assertEqual(r["status"], "no_threshold")
        self.assertIsNone(r["eta_days"])

    def test_gate_is_configurable_but_defaults_match_design(self):
        self.assertEqual(MIN_SAMPLES, 6)
        self.assertEqual(MIN_SPAN_SECONDS, 6 * 3600)


class ForecastResult(unittest.TestCase):
    def test_rising_trend_gives_eta(self):
        # 每小时 +1% ⇒ 每天 +24%; 当前 51%, 触顶线 80% ⇒ 还差 29% ⇒ 约 1.2 天
        r = forecast(series(12, 40, 1), 80, now=T0)
        self.assertEqual(r["status"], "ok")
        self.assertAlmostEqual(r["slope_per_day"], 24.0, places=6)
        self.assertAlmostEqual(r["eta_days"], (80 - 51) / 24.0, places=1)
        self.assertTrue(r["eta_at"] > T0)
        self.assertFalse(r["reversed"])
        self.assertIn("外推", format_eta(r))

    def test_falling_trend_has_no_eta(self):
        r = forecast(series(12, 80, -1), 80, now=T0)
        self.assertEqual(r["status"], "falling")
        self.assertIsNone(r["eta_days"])
        self.assertIn("下降", format_eta(r))

    def test_flat_series(self):
        r = forecast(series(12, 50, 0), 80, now=T0)
        self.assertEqual(r["status"], "flat")
        self.assertIsNone(r["eta_days"])

    def test_already_over_threshold(self):
        r = forecast(series(12, 85, 1), 80, now=T0)
        self.assertEqual(r["status"], "over")
        self.assertIsNone(r["eta_days"])

    def test_trend_reversal_blocks_eta(self):
        """前半段在涨、后半段在跌(刚清理过) ⇒ 整段拟合的触顶时间不可信。"""
        pts = series(8, 40, 2) + [(T0 + 8 * HOUR + i * HOUR, 56 - i * 2) for i in range(8)]
        r = forecast(pts, 80, now=T0)
        self.assertTrue(r["reversed"])
        self.assertIsNone(r["eta_days"])
        self.assertIn("转折", r["note"])

    def test_insufficient_text_is_readable(self):
        r = forecast(series(2, 10, 1), 80, now=T0)
        self.assertIn("样本不足", format_eta(r))


if __name__ == "__main__":
    unittest.main()
