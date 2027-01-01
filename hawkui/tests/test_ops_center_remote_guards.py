"""远端中枢（如 unit-mac-03）经 SSH 读取 MBP 守护状态的测试（hermetic）。"""
import json
import time
import unittest
from unittest.mock import patch

from hawkui import server


class RemoteGuardsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        server._REMOTE_GUARDS_CACHE.update({"at": 0.0, "data": None})
        self.addCleanup(server._REMOTE_GUARDS_CACHE.update, {"at": 0.0, "data": None})

    def _remote_payload(self, now):
        return {
            "com.local.fleet-net-heal": {"running": True, "age_s": 120},
            "com.local.fleet-tailscale-guard": {"running": True, "age_s": 180},
            "com.local.fleet-guard-watchdog": {"running": True, "age_s": 200},
            "com.local.fleet-task-audit": {"running": True, "age_s": 300},
            "com.local.fleet-service-probe": {"running": True, "age_s": None},
            "com.genesis.grafana-backup": {"running": True, "age_s": 500},
        }

    async def _call_center(self):
        now = time.time()
        with patch.object(server, "_http_json", return_value={"status": "error"}), \
             patch.object(server, "_http_text", return_value=f"fleet_service_probe_last_success_timestamp_seconds {now - 33.4}\n"), \
             patch.object(server, "FLEET_STATE", server.Path("/nonexistent-test-state")), \
             patch("subprocess.run") as mrun:
            mrun.return_value = type("R", (), {"stdout": "", "returncode": 0})()
            resp = await server.h_ops_center(None)
            return json.loads(resp.text), mrun

    async def test_remote_target_uses_ssh_guard_truth_not_local_launchctl(self):
        now = time.time()
        fake_remote = self._remote_payload(now)
        with patch.dict("os.environ", {"FLEET_GUARDS_SSH_TARGET": "xiamingxing@100.68.80.44"}, clear=False), \
             patch.object(server, "_fetch_remote_guards_via_ssh", return_value=fake_remote) as mfetch:
            body, _ = await self._call_center()
        self.assertEqual(len(body["guards"]), 6)
        by_label = {g["label"]: g for g in body["guards"]}
        self.assertIs(by_label["fleet-net-heal"]["running"], True)
        self.assertEqual(by_label["fleet-net-heal"]["age_s"], 120)
        self.assertIs(by_label["fleet-net-heal"]["stale"], False)
        self.assertIs(by_label["grafana-backup"]["running"], True)
        self.assertEqual(by_label["grafana-backup"]["age_s"], 500)
        # service-probe 用本地经 FLEET_PROBE_URL 隧道直采的新鲜度（约 33s）
        self.assertIs(by_label["fleet-service-probe"]["running"], True)
        self.assertGreaterEqual(by_label["fleet-service-probe"]["age_s"], 30)
        self.assertLess(by_label["fleet-service-probe"]["age_s"], 40)
        self.assertTrue(mfetch.called)

    async def test_remote_fetch_failure_yields_unknown_running_not_false(self):
        with patch.dict("os.environ", {"FLEET_GUARDS_SSH_TARGET": "xiamingxing@100.68.80.44"}, clear=False), \
             patch.object(server, "_fetch_remote_guards_via_ssh", return_value=None):
            body, _ = await self._call_center()
        self.assertEqual(len(body["guards"]), 6)
        for g in body["guards"]:
            self.assertIsNone(g["running"], g)
            self.assertIn(g["running"], [True, False, None])
        # service-probe 的新鲜度仍可经本地 FLEET_PROBE_URL 隧道取得
        sp = next(g for g in body["guards"] if g["label"] == "fleet-service-probe")
        self.assertIsNotNone(sp["age_s"])

    def test_helper_parses_ssh_stdout_and_caches_within_ttl(self):
        fake_data = {"com.local.fleet-net-heal": {"running": True, "age_s": 42}}
        fake_proc = type("P", (), {"returncode": 0, "stdout": json.dumps(fake_data) + "\n", "stderr": ""})()
        now = time.time()
        with patch.object(server.subprocess, "run", return_value=fake_proc) as mrun:
            r1 = server._fetch_remote_guards_via_ssh("user@host", "/tmp/key", now, ttl_s=45)
            r2 = server._fetch_remote_guards_via_ssh("user@host", "/tmp/key", now + 10, ttl_s=45)
        self.assertEqual(r1["com.local.fleet-net-heal"]["age_s"], 42)
        self.assertEqual(r2, r1)
        self.assertEqual(mrun.call_count, 1, "TTL 内应命中缓存不重复起 SSH")
        _, kwargs = mrun.call_args
        self.assertEqual(kwargs.get("timeout"), 15)

    def test_helper_returns_none_on_ssh_failure(self):
        fake_proc = type("P", (), {"returncode": 255, "stdout": "", "stderr": "timed out"})()
        with patch.object(server.subprocess, "run", return_value=fake_proc):
            res = server._fetch_remote_guards_via_ssh("user@host", "/tmp/key", time.time() + 99999, ttl_s=45)
        self.assertIsNone(res)

    async def test_default_no_remote_env_keeps_local_behavior(self):
        with patch.dict("os.environ", {"FLEET_GUARDS_SSH_TARGET": ""}, clear=False), \
             patch.object(server, "_http_json", return_value={"status": "error"}), \
             patch.object(server, "_http_text", return_value=""), \
             patch.object(server, "FLEET_STATE", server.Path("/nonexistent-test-state")), \
             patch.object(server, "_fetch_remote_guards_via_ssh", side_effect=AssertionError("default local mode must not ssh")):
            resp = await server.h_ops_center(None)
            body = json.loads(resp.text)
        self.assertEqual(len(body["guards"]), 6)
        # 非 mac（测试环境 platform 或空 launchctl）：本地模式不回填远端数据
        self.assertTrue(all(g["age_s"] is None for g in body["guards"]))


if __name__ == "__main__":
    unittest.main()
