"""观察域端点的新鲜度契约: 三域投影必须带主快照的新鲜度元数据。

背景: /api/domains 的对象各自按 observed_at 判新鲜度, 但底层主机快照可能整体
读取失败或已过期; 那时三域里的「正常」只是历史投影。若端点不下发这份元数据,
前端只能无条件把旧投影当当前状态展示 —— 与总览的「未知」口径不一致。
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

from hawkui import server


def _snapshot(**overrides):
    base = {
        "type": "snapshot", "ts": 1700000000, "age_s": 10.0, "stale_after_s": 900,
        "stale": False, "data_state": "KNOWN", "state_error": None,
        "hosts": {},
    }
    base.update(overrides)
    return base


class DomainsSourceMetadataTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.config_path = root / "config.json"
        self.state_dir = root / "state"
        self.state_dir.mkdir()
        for name in ("state.json", "history.jsonl", "alerts.json"):
            (self.state_dir / name).write_text("fixture\n", encoding="utf-8")
        for attribute in ("CONFIG_PATH", "CONFIG", "FLEET_STATE", "_cache", "_topo_cache"):
            original = getattr(server, attribute)
            self.addCleanup(setattr, server, attribute, original.copy() if isinstance(original, dict) else original)
        original_layer = server.cached_layer
        self.addCleanup(setattr, server, "cached_layer", original_layer)

    async def fetch(self, snapshot):
        client = TestClient(TestServer(server.make_app(
            config_path=self.config_path, state_path=self.state_dir)))
        self.addAsyncCleanup(client.close)
        await client.start_server()
        with patch.object(server, "build_snapshot", return_value=snapshot), \
             patch.object(server, "cached_layer", return_value={}), \
             patch.object(server, "ensure_network_layer", lambda: None), \
             patch.object(server, "read_thresholds_raw", return_value=None):
            async with client.get("/api/domains") as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers.get("Cache-Control"), "no-store")
                return await response.json()

    async def test_known_fresh_snapshot_is_propagated(self):
        data = await self.fetch(_snapshot())
        self.assertEqual(data["source"]["data_state"], "KNOWN")
        self.assertFalse(data["source"]["stale"])
        self.assertEqual(data["source"]["ts"], 1700000000)
        self.assertEqual(data["source"]["age_s"], 10.0)
        self.assertEqual(data["source"]["stale_after_s"], 900)
        self.assertIsNone(data["source"]["state_error"])
        self.assertEqual(set(data["domains"]), {"compute", "storage", "network"})

    async def test_failed_snapshot_marks_source_unknown(self):
        data = await self.fetch(_snapshot(data_state="UNKNOWN", state_error="invalid_snapshot",
                                          stale=True, ts=None, age_s=None))
        self.assertEqual(data["source"]["data_state"], "UNKNOWN")
        self.assertTrue(data["source"]["stale"])
        self.assertEqual(data["source"]["state_error"], "invalid_snapshot")
        self.assertIsNone(data["source"]["ts"])

    async def test_missing_source_defaults_to_unknown_rather_than_known(self):
        """新建/旧版 build_snapshot 若缺 data_state 键, 不得默认成 KNOWN。"""
        snapshot = _snapshot()
        snapshot.pop("data_state")
        data = await self.fetch(snapshot)
        self.assertEqual(data["source"]["data_state"], "UNKNOWN")


if __name__ == "__main__":
    unittest.main()
