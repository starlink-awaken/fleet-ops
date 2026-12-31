"""monitoring_scripts_drift 工具逻辑测试（hermetic，不连真实主机）。"""
import importlib.util
import json
import subprocess
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location("ms_drift_test", ROOT / "tools" / "monitoring_scripts_drift.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class MonitoringScriptsDriftTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load()

    def _fake_run_factory(self, override=None, fail_host=None):
        manifest = json.loads((ROOT / "deploy" / "monitoring-scripts" / "manifest.json").read_text())
        paths_to_item = {x["live_path"]: x for x in manifest["scripts"]}

        def fake_run(cmd, **kw):
            s = " ".join(cmd)
            if fail_host and fail_host in s:
                return subprocess.CompletedProcess(cmd, 255, "", "Connection timed out")
            lines = []
            joined = " ".join(cmd)
            for p, item in paths_to_item.items():
                if p in joined:
                    sha = (override or {}).get(item["file"], item["sha256"])
                    lines.append(f"{sha} {p}")
            return subprocess.CompletedProcess(cmd, 0, "\n".join(lines) + "\n", "")

        return fake_run

    def test_all_in_sync_returns_ok(self):
        with mock.patch.object(self.mod.subprocess, "run", side_effect=self._fake_run_factory()):
            res = self.mod.run_check()
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["drifted"], [])
        self.assertEqual(res["unreachable_hosts"], [])
        self.assertGreaterEqual(res["in_sync"], 9)

    def test_hash_mismatch_and_missing_flagged_not_ok(self):
        ov = {"bark_bridge.py": "f" * 64, "sink.py": "MISSING"}
        with mock.patch.object(self.mod.subprocess, "run", side_effect=self._fake_run_factory(override=ov)):
            res = self.mod.run_check()
        self.assertFalse(res["ok"])
        self.assertEqual({d["file"] for d in res["drifted"]}, {"bark_bridge.py", "sink.py"})

    def test_custom_manifest_path_supported(self):
        import tempfile
        m = json.loads((ROOT / "deploy" / "monitoring-scripts" / "manifest.json").read_text())
        with tempfile.TemporaryDirectory() as td:
            mp = Path(td) / "m.json"
            mp.write_text(json.dumps(m), encoding="utf-8")
            with mock.patch.object(self.mod.subprocess, "run", side_effect=self._fake_run_factory()):
                res = self.mod.run_check(manifest_path=str(mp))
            self.assertTrue(res["ok"])

    def test_git_repo_mode_reads_manifest_from_origin_ref_not_worktree(self):
        m = json.loads((ROOT / "deploy" / "monitoring-scripts" / "manifest.json").read_text())
        base_fake = self._fake_run_factory()
        def fake_run(cmd, **kw):
            if cmd and cmd[0] == "git":
                if "show" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, json.dumps(m), "")
                return subprocess.CompletedProcess(cmd, 0, "", "")
            return base_fake(cmd, **kw)
        with mock.patch.object(self.mod.subprocess, "run", side_effect=fake_run):
            res = self.mod.run_check(git_repo="/nonexistent-worktree-but-ref-ok")
        self.assertTrue(res["ok"])

    def test_unreachable_host_is_never_reported_as_ok(self):
        with mock.patch.object(self.mod.subprocess, "run", side_effect=self._fake_run_factory(fail_host="100.127.82.84")):
            res = self.mod.run_check()
        self.assertFalse(res["ok"])
        self.assertEqual(len(res["unreachable_hosts"]), 1)


if __name__ == "__main__":
    unittest.main()


class MonitoringScriptsDriftFallbackTest(unittest.TestCase):
    def test_fallback_transport_reaches_i9_when_lan_unreachable(self):
        spec = importlib.util.spec_from_file_location(
            "ms_drift_fb", ROOT / "tools" / "monitoring_scripts_drift.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        manifest = json.loads((ROOT / "deploy" / "monitoring-scripts" / "manifest.json").read_text())
        paths_to_item = {x["live_path"]: x for x in manifest["scripts"]}

        def fake_run(cmd, **kw):
            s = " ".join(cmd)
            if "192.168.77.215" in s:
                return subprocess.CompletedProcess(cmd, 255, "", "Connection timed out")
            lines = []
            for p, item in paths_to_item.items():
                if p in s:
                    lines.append(f"{item['sha256']} {p}")
            return subprocess.CompletedProcess(cmd, 0, "\n".join(lines) + "\n", "")

        with mock.patch.object(mod.subprocess, "run", side_effect=fake_run):
            res = mod.run_check()
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["unreachable_hosts"], [])
