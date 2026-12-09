"""自然漂移「成对证据」采集器的仓内契约测试。

⚠ 为什么要有这个采集器: §0.23 的遗留项要求「等下一次自然漂移时, 看
  `lms-resident.log` 与 fleet-ops 守护的 `event=shape_drift` 是否**成对出现**」。
  ⚠⚠ 但自然漂移**没有固定时刻** ⇒ ⇒ 人盯着不现实 ⇒ ⇒ 必须无人值守地自动采集。

⚠ 用例**只读日志文件**(不碰 LM Studio, 不碰生产)⇒ ⇒ 零生产风险。
"""
import importlib.util
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PAIR = REPO / "hosts" / "unit-mac-03" / "bin" / "lm-drift-pair.py"


def load_module():
    spec = importlib.util.spec_from_file_location("lm_drift_pair", PAIR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PAIR_MOD = load_module()


GUARD_LINE = (
    "2026-12-09T05:24:25Z level=WARN host=unit-mac-03 pid=1234 event=shape_drift "
    "identifier=google/gemma-4-e4b key=gemma-4-e4b-it index=2 drift=ctx parallel ttl "
    "expected_ctx=65536 observed_ctx=32768 expected_parallel=4 observed_parallel=1 "
    "expected_ttl=resident observed_ttl=1800000"
)
RESIDENT_DRIFT_LINE = (
    "2026-12-09 13:26:31 event=shape_drift identifier=google/gemma-4-e4b "
    "key=gemma-4-e4b-it drift=ctx parallel ttl observed_ctx=32768 observed_parallel=1 observed_ttl=1800000"
)
RESIDENT_ACTION_LINE = "2026-12-09 13:26:35 ✔ 纠正 gemma-4-e4b-it: 直接 load 已按策略形状替换(不卸载 ⇒ 无空窗)"


class TimeBaseTests(unittest.TestCase):
    """⚠⚠⚥ 两个日志**时基不同**(守护 UTC / 纠正方本地)⇒ ⇒ 必须各自解析后归一。"""

    def test_guard_timestamp_is_utc(self):
        ts = PAIR_MOD._parse_guard_ts("2026-12-09T05:24:25Z")
        self.assertEqual(ts.utcoffset().total_seconds(), 0)

    def test_resident_timestamp_is_local(self):
        ts = PAIR_MOD._parse_local_ts("2026-12-09 13:26:31")
        self.assertIsNotNone(ts.tzinfo)
        self.assertEqual(ts.utcoffset().total_seconds(), 8 * 3600,
                         "中枢本地时区应为 CST(UTC+8)")

    def test_the_two_logs_can_be_compared_after_parsing(self):
        # 守护 05:24:25Z == 本地 13:24:25 ⇒ ⇒ 归一后两者可比。
        g = PAIR_MOD._parse_guard_ts("2026-12-09T05:24:25Z")
        r = PAIR_MOD._parse_local_ts("2026-12-09 13:26:31")
        self.assertLess(abs((r - g).total_seconds()), 10 * 60,
                        "归一后同一事件的时间差应在分钟级")


class PairingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.guard = self.tmp / "guard.log"
        self.resident = self.tmp / "resident.log"
        self.evidence = self.tmp / "evidence.log"
        self.state = self.tmp / "state.json"
        self._env = {
            "GUARD_LOG": str(self.guard),
            "RESIDENT_LOG": str(self.resident),
            "EVIDENCE_LOG": str(self.evidence),
            "EVIDENCE_STATE": str(self.state),
        }
        self.saved = {k: os.environ.get(k) for k in self._env}
        os.environ.update(self._env)

    def tearDown(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write(self, guard_lines, resident_lines):
        self.guard.write_text("\n".join(guard_lines) + "\n", encoding="utf-8")
        self.resident.write_text("\n".join(resident_lines) + "\n", encoding="utf-8")

    def test_drift_without_correction_is_not_paired(self):
        self._write([GUARD_LINE], [])
        events = PAIR_MOD.collect()
        pairs = PAIR_MOD.pair(events)
        self.assertEqual(len(pairs), 1)
        self.assertFalse(pairs[0]["paired"], "没有纠正面漂移行 ⇒ 不算成对")

    def test_drift_with_correction_is_paired(self):
        self._write([GUARD_LINE], [RESIDENT_DRIFT_LINE, RESIDENT_ACTION_LINE])
        events = PAIR_MOD.collect()
        pairs = PAIR_MOD.pair(events)
        self.assertEqual(len(pairs), 1)
        self.assertTrue(pairs[0]["paired"], "两侧都有 ⇒ 成对")
        self.assertIsNotNone(pairs[0]["action"])
        self.assertEqual(pairs[0]["action"]["key"], "gemma-4-e4b-it")

    def test_drift_outside_the_window_is_not_paired(self):
        # ⚠ 守护 05:24:25Z(=本地 13:24:25); 纠正方在**第二天** ⇒ 超窗 ⇒ 不配。
        far = "2026-12-10 13:26:31 event=shape_drift identifier=google/gemma-4-e4b key=gemma-4-e4b-it drift=ctx"
        self._write([GUARD_LINE], [far])
        pairs = PAIR_MOD.pair(PAIR_MOD.collect())
        self.assertFalse(pairs[0]["paired"], "超窗 ⇒ 不算成对")

    def test_different_identifier_is_not_paired(self):
        other = ("2026-12-09 13:26:31 event=shape_drift identifier=glm-ocr "
                 "key=glm-ocr drift=ctx")
        self._write([GUARD_LINE], [other])
        pairs = PAIR_MOD.pair(PAIR_MOD.collect())
        self.assertFalse(pairs[0]["paired"], "identifier 不同 ⇒ 不配")

    def test_evidence_file_records_both_sides_verbatim(self):
        self._write([GUARD_LINE], [RESIDENT_DRIFT_LINE, RESIDENT_ACTION_LINE])
        self.assertEqual(PAIR_MOD.main(["--once"]), 0)
        text = self.evidence.read_text(encoding="utf-8")
        self.assertIn(GUARD_LINE, text, "观测面原文必须逐字入档")
        self.assertIn(RESIDENT_DRIFT_LINE, text, "纠正面原文必须逐字入档")
        self.assertIn(RESIDENT_ACTION_LINE, text, "纠正动作原文必须逐字入档")
        self.assertIn("成对", text)

    def test_second_run_does_not_duplicate_the_same_evidence(self):
        self._write([GUARD_LINE], [RESIDENT_DRIFT_LINE, RESIDENT_ACTION_LINE])
        PAIR_MOD.main(["--once"])
        first = self.evidence.read_text(encoding="utf-8")
        PAIR_MOD.main(["--once"])
        second = self.evidence.read_text(encoding="utf-8")
        self.assertEqual(first, second, "同一条漂移不得重复入档")

    def test_unpaired_drift_is_still_recorded(self):
        # ⚠ 未成对也要入档 ⇒ ⇒ 否则「纠正链路没闭环」这件事本身就没有证据。
        self._write([GUARD_LINE], [])
        PAIR_MOD.main(["--once"])
        text = self.evidence.read_text(encoding="utf-8")
        self.assertIn(GUARD_LINE, text)
        self.assertIn("未成对", text)

    def test_status_mode_does_not_write_evidence(self):
        self._write([GUARD_LINE], [RESIDENT_DRIFT_LINE])
        self.assertEqual(PAIR_MOD.main(["--status"]), 0)
        self.assertFalse(self.evidence.exists(), "--status 不得写证据文件")


class FilePresenceTests(unittest.TestCase):
    def test_collector_exists_in_the_repo(self):
        self.assertTrue(PAIR.is_file(), f"{PAIR} 不在仓库里")

    def test_collector_is_executable(self):
        self.assertTrue(os.access(PAIR, os.X_OK), "采集器必须可执行")

    def test_collector_is_python3(self):
        self.assertTrue(PAIR.read_text(encoding="utf-8").startswith("#!/usr/bin/env python3"))


if __name__ == "__main__":
    unittest.main()
