"""drift_check.repo_sync_findings 的中枢全仓同步健康判据契约测试。"""
from __future__ import annotations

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

import drift_check  # noqa: E402


class RepoSyncFindingsTests(unittest.TestCase):
    def test_fresh_in_flight_blocked_is_not_alerted(self):
        doc = {"ts": 1000.0, "last_fetch_ok": 990.0, "status": "blocked",
               "reason": "in-flight local changes protected"}
        self.assertEqual(drift_check.repo_sync_findings(doc, 1100.0), [])

    def test_missing_state_doc_warns_status_file(self):
        fs = drift_check.repo_sync_findings(None, 1000.0)
        self.assertEqual(len(fs), 1)
        self.assertEqual((fs[0]["kind"], fs[0]["key"], fs[0]["severity"]), ("repo-sync", "status-file", "warn"))

    def test_stale_fetch_older_than_threshold_warns(self):
        doc = {"ts": 100000.0, "last_fetch_ok": 100000.0 - 90000, "status": "in-sync"}
        fs = drift_check.repo_sync_findings(doc, 100000.0, max_fetch_age_sec=86400)
        self.assertTrue(any(f["key"] == "fetch-stale" for f in fs))

    def test_stale_state_timestamp_warns_scheduler_dead(self):
        doc = {"ts": 1000.0, "last_fetch_ok": 995.0, "status": "in-sync"}
        fs = drift_check.repo_sync_findings(doc, 1000.0 + 6000, max_run_age_sec=5400)
        self.assertTrue(any(f["key"] == "status-stale" for f in fs))

    def test_missing_last_fetch_ok_warns_and_from_disk_reads_repo_sync_path(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            self.assertEqual(
                drift_check.repo_sync_findings_from_disk.__name__,
                "repo_sync_findings_from_disk",
            )
            with mock.patch.object(drift_check, "state_dir", return_value=base):
                fs = drift_check.repo_sync_findings_from_disk(now=1000.0)
                self.assertTrue(any(f["key"] == "status-file" for f in fs))
                rp = base / "repo-sync"
                rp.mkdir()
                (rp / "state.json").write_text(json.dumps(
                    {"ts": 1000.0, "last_fetch_ok": 1000.0, "status": "in-sync"}
                ))
                self.assertEqual(drift_check.repo_sync_findings_from_disk(now=1000.0), [])


if __name__ == "__main__":
    unittest.main()
