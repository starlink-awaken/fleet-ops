import contextlib
import io
import json
import sys
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from types import SimpleNamespace
from unittest.mock import patch

from hawkui.observation import STALE_AFTER_S, project_host

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import collect  # noqa: E402


def host(hid):
    return {"id": hid, "status": "active", "zone": "lab", "tier": 1, "role": "worker"}


class ObservationTimestampsTests(unittest.TestCase):
    def setUp(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.state_dir = Path(temp_dir.name)
        self.state_file = self.state_dir / "state.json"

    def run_collect(self, ts, *selection):
        argv = ["collect.py"]
        for name in selection:
            argv.extend(("--only", name))
        with (
            patch.object(collect.sys, "argv", argv),
            patch.object(collect, "load_inventory", return_value=[host("old"), host("fresh")]),
            patch.object(collect, "load_toml", return_value={}),
            patch.object(collect, "local_host_id", return_value="test-collector"),
            patch.object(collect, "state_dir", return_value=self.state_dir),
            patch.object(collect, "probe_host", side_effect=lambda *_: {"state": "up"}),
            patch.object(collect, "time", SimpleNamespace(time=lambda: ts)),
            patch.object(collect, "subprocess", SimpleNamespace(run=lambda *_a, **_kw: SimpleNamespace(stdout=""))),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(collect.main(), 0)
        return json.loads(self.state_file.read_text())

    def test_preserves_legacy_full_sample_across_consecutive_partials(self):
        self.state_file.write_text(json.dumps({"ts": 1000, "hosts": {"old": {"state": "up"}}}))

        for ts in (2000, 3000):
            snapshot = self.run_collect(ts, "fresh")
            with self.subTest(ts=ts):
                old = project_host("old", snapshot["hosts"]["old"], snapshot, ts + 1)
                fresh = project_host("fresh", snapshot["hosts"]["fresh"], snapshot, ts + 1)
                self.assertTrue(old["carried_forward"])
                self.assertEqual(old["observed_at"], 1000)
                self.assertGreater(old["observation_age_s"], STALE_AFTER_S)
                self.assertEqual(snapshot["hosts"]["old"].get("observed_at"), 1000)
                self.assertEqual(fresh["observed_at"], ts)
                self.assertEqual(snapshot["hosts"]["fresh"]["observed_at"], ts)

    def test_partial_recovers_only_previously_selected_legacy_sample(self):
        self.state_file.write_text(json.dumps({
            "ts": 1000,
            "collection_scope": "partial",
            "selected_host_ids": ["old"],
            "hosts": {
                "old": {"state": "up"},
                "stale": {"state": "up"},
                "invalid": {"state": "up", "observed_at": 9000},
            },
        }))
        for ts in (2000, 3000):
            snapshot = self.run_collect(ts, "fresh")
            with self.subTest(ts=ts):
                self.assertEqual(snapshot["hosts"]["old"].get("observed_at"), 1000)
                for hid in ("stale", "invalid"):
                    projected = project_host(hid, snapshot["hosts"][hid], snapshot, ts + 1)
                    self.assertIsNone(snapshot["hosts"][hid]["observed_at"])
                    self.assertIsNone(projected["observation_age_s"])
                    self.assertEqual(projected["observation_time_status"], "unknown")

    def test_partial_publishes_when_carried_record_has_oversized_epoch(self):
        self.state_file.write_text(json.dumps({
            "ts": 1000, "hosts": {"old": {"state": "up", "observed_at": 10**400}},
        }))
        for ts in (2000, 3000):
            with self.subTest(ts=ts):
                snapshot = self.run_collect(ts, "fresh")
                self.assertEqual(snapshot["ts"], ts)
                self.assertEqual(snapshot["hosts"]["fresh"]["observed_at"], ts)
                old = project_host("old", snapshot["hosts"]["old"], snapshot, ts + 1)
                self.assertIsNone(snapshot["hosts"]["old"]["observed_at"])
                self.assertTrue(old["carried_forward"])
                self.assertEqual(old["observation_time_status"], "unknown")

    def test_legacy_partial_projection_cannot_own_an_unselected_sample(self):
        record = {"state": "up"}
        state = {"ts": 1000, "collection_scope": "partial", "selected_host_ids": ["fresh"]}
        self.assertEqual(project_host("fresh", record, state, 1001)["observed_at"], 1000)
        self.assertIsNone(project_host("old", record, state, 1001)["observed_at"])
        self.assertIsNone(project_host("fresh", {"state": "up", "observed_at": False}, state, 1001)["observed_at"])
        state["selected_host_ids"] = "fresh"
        self.assertIsNone(project_host("fresh", record, state, 1001)["observed_at"])

    def test_full_refresh_preserves_scope_and_replaces_old_times(self):
        self.run_collect(1000, "fresh")
        snapshot = self.run_collect(2000)
        self.assertNotIn("collection_scope", snapshot)
        self.assertNotIn("selected_host_ids", snapshot)
        self.assertEqual(set(snapshot["hosts"]), {"old", "fresh"})
        for hid, record in snapshot["hosts"].items():
            self.assertEqual(record.get("observed_at"), 2000)
            self.assertFalse(project_host(hid, record, snapshot, 2001)["carried_forward"])
        row = json.loads((self.state_dir / "history.jsonl").read_text().splitlines()[-1])
        self.assertEqual(set(row), {"ts", "old", "fresh"})

    def test_collect_populates_observation_source_and_result(self):
        with (
            patch.object(collect.sys, "argv", ["collect.py"]),
            patch.object(collect, "load_inventory", return_value=[
                {**host("test-collector"), "reach": "tailnet"},
                {**host("peer"), "reach": "via"},
                {**host("win"), "reach": "tailnet"},
            ]),
            patch.object(collect, "load_toml", return_value={}),
            patch.object(collect, "local_host_id", return_value="test-collector"),
            patch.object(collect, "state_dir", return_value=self.state_dir),
            # ⚠ probe_host 在 ThreadPoolExecutor 里并发调用 ⇒ 列表式 side_effect 的
            # 消费顺序 = 线程调度顺序 ⇒ 错位(测试天生 flaky) ⇒ 按主机的 id 分派。
            patch.object(collect, "probe_host", side_effect=lambda h, me, v6: {
                "test-collector": {"state": "up"},
                "peer": {"state": "down", "observation_result": "timeout", "reason": "超时"},
                "win": {"state": "skipped", "reason": "windows/active"},
            }[h["id"]]),
            patch.object(collect, "time", SimpleNamespace(time=lambda: 2000)),
            patch.object(collect, "subprocess", SimpleNamespace(run=lambda *_a, **_kw: SimpleNamespace(stdout=""))),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(collect.main(), 0)
        snapshot = json.loads(self.state_file.read_text())
        self.assertEqual(snapshot["hosts"]["test-collector"]["observation_source"],
                         {"collector": "test-collector", "transport": "local"})
        self.assertEqual(snapshot["hosts"]["test-collector"]["observation_result"], "success")
        self.assertEqual(snapshot["hosts"]["peer"]["observation_source"],
                         {"collector": "test-collector", "transport": "via"})
        self.assertEqual(snapshot["hosts"]["peer"]["observation_result"], "timeout")
        self.assertEqual(snapshot["hosts"]["win"]["observation_source"],
                         {"collector": "test-collector", "transport": "none"})
        self.assertEqual(snapshot["hosts"]["win"]["observation_result"], "skipped")

    def test_legacy_record_falls_back_to_top_level_collector(self):
        state = {"ts": 1000, "collector": "control-01"}
        projected = project_host("studio-01", {"state": "up"}, state, 1005)
        self.assertEqual(projected["observation_source"], {"collector": "control-01", "transport": "unknown"})


if __name__ == "__main__":
    unittest.main()
