"""ops_console 访问计数（A5 使用量化）的回归测试。

口径要求：
- 只计「页面 / 」与「数据接口 /api/observe」——这两类才代表"有人在使用"。
- /healthz 是自检、favicon 是浏览器噪声，**不计数**（否则虚增 L4 证据）。
- 只记天数/入口/次数，不记 IP/UA。
- 落盘只保留最近 N 天。
"""

import json
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest import mock

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import ops_console  # noqa: E402


class AccessBucketTest(unittest.TestCase):
    def test_page_and_api_are_counted(self):
        self.assertEqual(ops_console._access_bucket("/"), "/")
        self.assertEqual(ops_console._access_bucket("/index.html"), "/")
        self.assertEqual(ops_console._access_bucket("/api/observe"), "/api/observe")

    def test_selfcheck_and_noise_are_not_counted(self):
        for p in ("/healthz", "/favicon.ico", "/api/other", "/robots.txt"):
            self.assertIsNone(ops_console._access_bucket(p), p)


class AccessBumpFlushTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
        self._tmp.close()
        Path(self._tmp.name).unlink(missing_ok=True)
        self._p = mock.patch.object(ops_console, "ACCESS_STATE", Path(self._tmp.name))
        self._p.start()
        ops_console._ACCESS_MEM.clear()
        ops_console._ACCESS_LAST_FLUSH[0] = 0.0

    def tearDown(self):
        self._p.stop()
        ops_console._ACCESS_MEM.clear()
        Path(self._tmp.name).unlink(missing_ok=True)

    def test_bump_ignores_healthz(self):
        ops_console._access_bump("/healthz")
        self.assertEqual(ops_console._ACCESS_MEM, {})

    def test_bump_counts_page_and_api(self):
        ops_console._access_bump("/")
        ops_console._access_bump("/api/observe")
        ops_console._access_bump("/api/observe")
        day = list(ops_console._ACCESS_MEM.values())[0]
        self.assertEqual(day["/"], 1)
        self.assertEqual(day["/api/observe"], 2)

    def test_flush_persists_and_clears_memory(self):
        ops_console._access_bump("/")
        ops_console._access_flush(force=True)
        self.assertEqual(ops_console._ACCESS_MEM, {})
        disk = json.loads(Path(self._tmp.name).read_text())
        self.assertEqual(sum(sum(b.values()) for b in disk.values()), 1)

    def test_flush_merges_with_existing_disk(self):
        Path(self._tmp.name).write_text(json.dumps({"2026-12-09": {"/": 5}}), encoding="utf-8")
        ops_console._access_bump("/")
        ops_console._access_flush(force=True)
        disk = json.loads(Path(self._tmp.name).read_text())
        self.assertEqual(disk["2026-12-09"]["/"], 5)  # 旧数据保留

    def test_summary_shape(self):
        ops_console._access_bump("/")
        ops_console._access_flush(force=True)
        s = ops_console._access_summary()
        self.assertEqual(s["days_recorded"], 1)
        self.assertEqual(s["last7_total"], 1)
        self.assertIn("不记 IP", s["note"])

    def test_retention_keeps_recent_days(self):
        old = {f"2020-01-{d:02d}": {"/": 1} for d in range(1, 32)}
        Path(self._tmp.name).write_text(json.dumps(old), encoding="utf-8")
        ops_console._access_bump("/")
        ops_console._access_flush(force=True)
        disk = json.loads(Path(self._tmp.name).read_text())
        self.assertLessEqual(len(disk), ops_console._ACCESS_KEEP_DAYS)


if __name__ == "__main__":
    unittest.main()
