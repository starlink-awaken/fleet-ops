"""The external daily report keeps local service incidents out of its body."""

import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import daily_report

NOW = 100000


class DailyReportLocalEvents(unittest.TestCase):
    def render(self, *events):
        with TemporaryDirectory() as directory, \
             patch.dict(os.environ, {"FLEET_OPS_STATE": directory}), \
             patch.object(daily_report, "push", side_effect=AssertionError("rendering must stay local")):
            state_dir = Path(directory)
            (state_dir / "events.jsonl").write_text("\n".join(
                json.dumps({"ts": NOW, "action": "sent", "severity": "warn", **event})
                for event in events
            ))
            (state_dir / "history.jsonl").write_text(
                json.dumps({"ts": NOW, "ordinary": {}}) + "\n"
                + json.dumps({"ts": NOW - 1, "ordinary": {}}) + "\n"
            )
            (state_dir / "state.json").write_text(json.dumps({
                "hosts": {"ordinary": {"state": "up", "disk_used_pct": 27}},
                "services": {"internal": {"message": "hidden service projection"}},
            }))
            (state_dir / "alerts.json").write_text(json.dumps({
                "host/svc:internal:tcp": {"msg": "hidden service alert state"},
            }))
            return daily_report.build(NOW)

    def test_mixed_events_omit_service_keys_messages_and_counts(self):
        body = self.render(
            {"key": "ordinary/disk", "msg": "disk usage"},
            {"key": "ordinary/disk", "msg": "disk usage"},
            {"key": "host/svc:internal:tcp", "msg": "hidden unmarked endpoint"},
            {"key": "infra-ops-01/svc:feed-source", "msg": "hidden stale source"},
            {"key": "ordinary/renamed", "msg": "hidden marked event", "source_event_id": "test"},
            {"key": "ordinary/renamed", "msg": "hidden empty marker", "source_event_id": None},
        )
        self.assertIn("告警 1 项 2 次", body)
        self.assertIn("ordinary/disk ×2  disk usage", body)
        self.assertIn("可用率: 1/1 台", body)
        self.assertIn("ordinary=27%", body)
        self.assertNotIn("svc:", body)
        self.assertNotIn("ordinary/renamed", body)
        self.assertNotIn("hidden", body)

    def test_all_service_events_leave_the_external_digest_empty(self):
        body = self.render(
            {"key": "svc:feed-source", "msg": "hidden service key without host"},
            {"key": "host/check", "msg": "hidden source event", "source_event_id": "test"},
        )
        self.assertIn("告警: 24h 无推送事件", body)
        self.assertNotIn("hidden", body)


if __name__ == "__main__":
    unittest.main()
