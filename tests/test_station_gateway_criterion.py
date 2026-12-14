"""站网关判据候选评估器(2026-12-10, 台账 §0.43 §0.45 的第二步)。

背景:
  · §0.31 第三层的判据**必须拿数据选** ⇒ ⇒ 24 小时只记不报的观测跑完后, 由本工具
    从样本里算出: 各候选口径的命中率 / 抖动 / **口径之间是否打架** ⇒ ⇒
    「打架」是最关键的信号: 两个口径在同一时刻结论不同 ⇒ ⇒ 那个口径不能单独当判据。

⚠ 最关键的一条契约是 **fail-closed**: 样本不足 ⇒ ⇒ 结论一律「不可判定」
  ⇒ ⇒ 绝不拿半截数据去定判据(读不到 ≠ 正常)。2026-12-10 实测: 观测刚起时只有
  3 个样本 ⇒ ⇒ 工具正确地拒绝了给结论。
"""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import station_gateway_criterion as sgc  # noqa: E402

TS = "2026-12-10T{:02d}:00:00+0800"


def sample(i: int, icmp="ok", tcp443="ok", tcp80="ok", rtt=None):
    row = {"ts": TS.format(i % 24), "gateway": "192.168.77.1", "icmp": icmp,
           "tcp443": tcp443, "tcp80": tcp80, "alert": False}
    if rtt is not None:
        row["icmp_ms"] = rtt
    return row


class FailClosed(unittest.TestCase):
    """样本不足 ⇒ ⇒ 不可判定。"""

    def test_empty_is_undecidable(self):
        out = sgc.analyze([], 24)
        self.assertEqual(out["verdict"], "undecidable")
        self.assertIn("样本为空", out["reason"])

    def test_unreadable_is_undecidable(self):
        out = sgc.analyze([], 24, err="OSError: no such file")
        self.assertEqual(out["verdict"], "undecidable")
        self.assertIn("读不到", out["reason"])

    def test_short_window_is_undecidable(self):
        """3 个样本、窗口 0.14h ⇒ ⇒ 拒绝给结论(实测踩过的那一态)。"""
        samples = [sample(i) for i in range(3)]
        out = sgc.analyze(samples, 24)
        self.assertEqual(out["verdict"], "undecidable")
        self.assertIn("样本不足", out["reason"])

    def test_window_but_too_few_samples_is_undecidable(self):
        """窗口够长但样本数不够 ⇒ ⇒ 仍然不可判定(可能是 cron 只跑了几次)。"""
        samples = [sample(i) for i in range(3)]
        samples[0]["ts"] = "2026-12-09T13:00:00+0800"
        out = sgc.analyze(samples, 24)
        self.assertEqual(out["verdict"], "undecidable")


class CriterionSelection(unittest.TestCase):
    def _full(self, **kw):
        """造一个「窗口 24h + 289 样本」的样本集, 默认全部 ok。

        ⚠ 窗口必须**真的够 24h**: 5 分钟一个样本时, 288 个样本只覆盖 23h55m ⇒ ⇒
          会先被「样本不足」拦下 ⇒ ⇒ 断言根本走不到被测分支。2026-12-10 实测踩过:
          三项用例一起失败, 原因不是评估器错, 是**造数窗口不够长**(23.92h < 24h)。
        """
        base = datetime(2026, 12, 9, 0, 0, 0, tzinfo=timezone(timedelta(hours=8)))
        samples = []
        for i in range(289):  # 288 * 5min = 24h ⇒ ⇒ 末样本 = 首样本 + 24h
            row = sample(i, rtt=1.0 + (i % 7))
            row["ts"] = (base + timedelta(minutes=5 * i)).strftime("%Y-%m-%dT%H:%M:%S%z")
            samples.append(row)
        for idx, patch in kw.items():
            samples[idx].update(patch)
        return samples

    def test_no_failure_observed_is_undecidable(self):
        """窗口内一次都没失败 ⇒ ⇒ 只能证明「没误报」, 不能证明「不漏报」⇒ ⇒ 不可判定。"""
        out = sgc.analyze(self._full(), 24)
        self.assertEqual(out["verdict"], "undecidable")
        self.assertIn("没失败过", out["reason"])

    def test_conflicting_criteria_is_undecidable(self):
        """两个口径打架 ⇒ ⇒ 口径本身不一致 ⇒ ⇒ 定不了判据。"""
        samples = self._full()
        samples[10].update({"icmp": "fail", "tcp443": "ok"})
        samples[20].update({"icmp": "ok", "tcp443": "fail"})
        out = sgc.analyze(samples, 24)
        self.assertEqual(out["verdict"], "undecidable")
        self.assertIn("打架", out["reason"])
        self.assertGreater(out["disagreements"]["icmp|tcp443"]["disagree"], 0)

    def test_consistent_criterion_with_failures_is_candidate(self):
        """三个口径一致、且都抓到过失败 ⇒ ⇒ 给出候选口径。"""
        samples = self._full()
        for i in (10, 11, 12):
            samples[i].update({"icmp": "fail", "tcp443": "fail", "tcp80": "fail"})
        out = sgc.analyze(samples, 24)
        self.assertEqual(out["verdict"], "candidate")
        self.assertIn("icmp", out["reason"] + " " + str(out.get("ranked")))
        self.assertEqual(len(out["outages"]["icmp"]), 1)
        self.assertEqual(out["outages"]["icmp"][0]["samples"], 3)

    def test_unavailable_does_not_count_as_disagreement(self):
        """「unavailable」是读不到, 不是判为不可达 ⇒ ⇒ 不算打架, 但单独计数。"""
        samples = self._full()
        samples[5].update({"icmp": "unavailable"})
        out = sgc.analyze(samples, 24)
        self.assertEqual(out["disagreements"]["icmp|tcp443"]["disagree"], 0)
        self.assertEqual(out["disagreements"]["icmp|tcp443"]["unknown_involved"], 1)

    def test_conflict_count_is_symmetric(self):
        """⚠ 2026-12-10 实测踩过: 冲突数按 `a|b` 取值, 而 pairs 的键是按 CRITERIA 顺序
        生成的 ⇒ ⇒ 查 "tcp80|icmp" 查不到 ⇒ ⇒ 冲突数被**少算成 0** ⇒ ⇒ 打架的口径
        会被误选成「无冲突的最佳候选」⇒ ⇒ 取值必须与顺序无关。"""
        samples = self._full()
        samples[10].update({"icmp": "fail"})
        out = sgc.analyze(samples, 24)
        pairs = out["disagreements"]
        for row in out["ranked"]:
            key = row["criterion"]
            expected = max(pairs[p]["disagree"] for p in pairs if key in p.split("|"))
            self.assertEqual(row["conflicts_with_others"], expected,
                             f"{key} 的冲突数被少算/多算了 ⇒⇒ 排序会被带偏")


class BadLinesAreVisible(unittest.TestCase):
    """⚠ 坏行不许静默: 「悄悄少一个样本」= 「悄悄少一份证据」(读不到 ≠ 没有的同族问题)。"""

    def test_load_samples_counts_bad_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "s.jsonl"
            p.write_text('{"ts":"2026-12-10T00:00:00+0800"}\nnot json\n[1,2]\n',
                         encoding="utf-8")
            samples, err, skipped = sgc.load_samples(p)
            self.assertIsNone(err)
            self.assertEqual(len(samples), 1)
            self.assertEqual(skipped, 2)

    def test_skipped_lines_reported(self):
        out = sgc.analyze([sample(i) for i in range(3)], 24, skipped=7)
        self.assertEqual(out["skipped_lines"], 7)
        self.assertEqual(out["verdict"], "undecidable")


class UnknownRateGate(unittest.TestCase):
    """⚠ 2026-12-10 实测踩过: 旧版**从不检查** unknown_rate, 却在结论文案里宣称
    「无不可判定」⇒ ⇒ 输出说谎 ⇒ ⇒ 这里钉住真正的门槛。"""

    def test_too_many_unknowns_is_undecidable(self):
        samples = CriterionSelection()._full()
        for i in range(30):  # 30/289 ≈ 10.4% > 5%
            samples[i].update({"icmp": "unavailable", "tcp443": "unavailable",
                               "tcp80": "unavailable"})
        out = sgc.analyze(samples, 24)
        self.assertEqual(out["verdict"], "undecidable")
        self.assertIn("不可判定率", out["reason"])

    def test_candidate_reason_states_the_real_rate(self):
        samples = CriterionSelection()._full()
        for i in (10, 11, 12):
            samples[i].update({"icmp": "fail", "tcp443": "fail", "tcp80": "fail"})
        out = sgc.analyze(samples, 24)
        self.assertEqual(out["verdict"], "candidate")
        self.assertIn("不可判定率 0.0%", out["reason"])


class RttStats(unittest.TestCase):
    """⚠ 实测踩过的坑: icmp_ms 曾被写成字符串 ⇒ ⇒ 统计会静默变空。"""

    def test_numeric_string_is_tolerated(self):
        samples = [sample(i, rtt="12.5") for i in range(3)]
        stats = sgc.criterion_stats(samples)
        self.assertEqual(stats["icmp"]["rtt_ms"]["p50"], 12.5)
        self.assertEqual(stats["icmp"]["rtt_ms"]["max"], 12.5)

    def test_number_is_used(self):
        samples = [sample(i, rtt=3.25) for i in range(3)]
        stats = sgc.criterion_stats(samples)
        self.assertEqual(stats["icmp"]["rtt_ms"]["p50"], 3.25)

    def test_missing_rtt_is_not_counted(self):
        samples = [sample(i) for i in range(3)]
        stats = sgc.criterion_stats(samples)
        self.assertIsNone(stats["icmp"]["rtt_ms"]["p50"])


class ObserverEmitsNumber(unittest.TestCase):
    """观测器必须把 icmp_ms 写成**数字**(契约, 防回归)。"""

    def test_sample_type(self):
        import subprocess
        script = Path(__file__).resolve().parent.parent / "hosts" / "unit-mac-03" / "bin" / "station-gateway-observer.sh"
        with tempfile.TemporaryDirectory() as tmp:
            import os
            env = dict(os.environ)
            env.update({"HOME": tmp, "STATION_PING": "/nonexistent/ping",
                        "STATION_NC": "/nonexistent/nc"})
            out = subprocess.run(["/bin/sh", str(script)], capture_output=True, text=True, env=env,
                                stdin=subprocess.DEVNULL, timeout=60)  # §0.53: 断 stdin + 兜底超时
            self.assertEqual(out.returncode, 0, out.stderr)
            row = json.loads(out.stdout.strip())
            self.assertIn("icmp_ms", row)
            self.assertTrue(row["icmp_ms"] is None or isinstance(row["icmp_ms"], (int, float)),
                            f"icmp_ms 必须是数字或 null, 实得 {row['icmp_ms']!r}")


if __name__ == "__main__":
    unittest.main()
