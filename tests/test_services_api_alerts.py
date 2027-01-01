"""services_api.active_alerts 的分桶与排序。

目的：把 160+ 条历史告警收敛成「现在到底什么坏了」。三条不变量：
  1. resolved 的不进任何桶
  2. 已静默（silenced_until > now）单列 silenced，不污染 firing 也不彻底隐形
  3. 超过 stale_hours 未更新的进 stale —— 通常意味着**上报源断了**，
     比告警本身更值得注意，不能和普通 firing 混在一起

用 unittest.TestCase：`make test` 走 `unittest discover`，不收集模块级 pytest 函数。
"""
from __future__ import annotations

import json
import tempfile
import time
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest import mock

from tools import services_api


class ActiveAlertsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, payload: dict, **kw):
        p = self.dir / "alerts.json"
        p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        with mock.patch.object(services_api, "ALERTS", p):
            return services_api.active_alerts(**kw)

    def test_resolved_excluded(self):
        now = time.time()
        out = self._run({"a/reach": {"status": "resolved", "severity": "crit", "last_ts": now}})
        self.assertEqual(out["firing_count"], 0)
        self.assertEqual(out["stale_count"], 0)
        self.assertEqual(out["silenced_count"], 0)

    def test_silenced_goes_to_own_bucket(self):
        now = time.time()
        out = self._run({"retired/reach": {
            "status": "firing", "severity": "info", "last_ts": now,
            "silenced_until": now + 86400,
        }})
        self.assertEqual(out["firing_count"], 0, "静默中的告警不应出现在 firing")
        self.assertEqual(out["silenced_count"], 1)
        self.assertEqual(out["silenced"][0]["key"], "retired/reach")

    def test_stale_split_by_age(self):
        now = time.time()
        out = self._run({
            "fresh/x": {"status": "firing", "severity": "warn", "last_ts": now - 60},
            "old/x": {"status": "firing", "severity": "crit", "last_ts": now - 200 * 3600},
        }, stale_hours=24)
        self.assertEqual([a["key"] for a in out["firing"]], ["fresh/x"])
        self.assertEqual([a["key"] for a in out["stale"]], ["old/x"])
        self.assertTrue(out["stale"][0]["stale"])

    def test_severity_ordering_crit_first(self):
        now = time.time()
        out = self._run({
            "b/info": {"status": "firing", "severity": "info", "last_ts": now},
            "c/crit": {"status": "firing", "severity": "crit", "last_ts": now},
            "a/warn": {"status": "firing", "severity": "warn", "last_ts": now},
        })
        self.assertEqual([a["severity"] for a in out["firing"]], ["crit", "warn", "info"])

    def test_missing_file_is_empty_not_crash(self):
        p = self.dir / "nope.json"
        with mock.patch.object(services_api, "ALERTS", p):
            out = services_api.active_alerts()
        self.assertEqual(out["firing_count"], 0)
        self.assertEqual(out["total_tracked"], 0)


if __name__ == "__main__":
    unittest.main()
