"""monitoring_scripts_drift 工具逻辑测试（hermetic，不连真实主机）。"""
import importlib.util
import hashlib
import json
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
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

    def setUp(self):
        self._real_local_hashes = self.mod.local_hashes

        def fake_local_hashes(paths):
            manifest = json.loads((ROOT / "deploy" / "monitoring-scripts" / "manifest.json").read_text())
            by_path = {x["live_path"]: x for x in manifest["scripts"] if x["live_host"] == self.mod.LOCAL_HOST}
            return {p: by_path[p]["sha256"] if p in by_path else "MISSING" for p in paths}

        patcher = mock.patch.object(self.mod, "local_hashes", side_effect=fake_local_hashes)
        patcher.start()
        self.addCleanup(patcher.stop)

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

    def test_local_hashes_real_files_and_missing(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            f1 = Path(td) / "a.py"
            raw = b"print('ok')\n"
            f1.write_bytes(raw)
            missing = str(Path(td) / "nope.py")
            out = self._real_local_hashes([str(f1), missing])
            self.assertEqual(out[str(f1)], hashlib.sha256(raw).hexdigest())
            self.assertEqual(out[missing], "MISSING")

    def test_local_host_drifted_install_is_flagged_not_ok(self):
        manifest = json.loads((ROOT / "deploy" / "monitoring-scripts" / "manifest.json").read_text())
        target = next(x for x in manifest["scripts"] if x["live_host"] == self.mod.LOCAL_HOST)
        def bad_local(paths):
            by_p = {x["live_path"]: x["sha256"] for x in manifest["scripts"]}
            return {p: ("f" * 64 if p == target["live_path"] else by_p[p]) for p in paths}
        with mock.patch.object(self.mod, "local_hashes", side_effect=bad_local):
            res = self.mod.run_check()
        self.assertFalse(res["ok"], res)
        self.assertIn(target["file"], {d["file"] for d in res["drifted"]})

    def test_local_host_manifest_entries_match_tools_source(self):
        manifest = json.loads((ROOT / "deploy" / "monitoring-scripts" / "manifest.json").read_text())
        local_items = [x for x in manifest["scripts"] if x["live_host"] == self.mod.LOCAL_HOST]
        self.assertEqual(len(local_items), 7)
        for item in local_items:
            src = ROOT / "tools" / item["file"]
            self.assertTrue(src.is_file(), item["file"])
            self.assertEqual(hashlib.sha256(src.read_bytes()).hexdigest(), item["sha256"],
                             f"{item['file']} 仓库 tools/ 源文件已改但 manifest 安装钉值未同步")

    def test_proxy_and_watchdog_entries_match_tools_source(self):
        manifest = json.loads((ROOT / "deploy" / "monitoring-scripts" / "manifest.json").read_text())
        expected_sources = {
            "ts_controlplane_proxy.py": "ts_controlplane_proxy.py",
            "ts_controlplane_upstream.py": "ts_controlplane_proxy.py",
            "ts_proxy_watchdog.sh": "ts_proxy_watchdog.sh",
        }
        items = [x for x in manifest["scripts"] if x["file"] in expected_sources]
        self.assertEqual(len(items), 3)
        for item in items:
            src = ROOT / "tools" / expected_sources[item["file"]]
            self.assertTrue(src.is_file(), str(src))
            self.assertEqual(
                hashlib.sha256(src.read_bytes()).hexdigest(), item["sha256"],
                f"{item['file']} 的 tools/ 源已变更，请同步 deploy/monitoring-scripts 快照、manifest 与线上",
            )

    def test_new_tunnel_keepalive_entries_match_tools_source(self):
        manifest = json.loads((ROOT / "deploy" / "monitoring-scripts" / "manifest.json").read_text())
        expected = {
            "mac04_nodeexporter_tunnel_keepalive.sh",
            "obs_lxc_prom_forward.sh",
            "mac04_node_exporter_loopback.sh",
            "lxc_nodeexporter_tunnel_keepalive.sh",
        }
        items = [x for x in manifest["scripts"] if x["file"] in expected]
        self.assertEqual(len(items), 4)
        for item in items:
            src = ROOT / "tools" / item["file"]
            self.assertTrue(src.is_file(), str(src))
            self.assertEqual(
                hashlib.sha256(src.read_bytes()).hexdigest(), item["sha256"],
                f"{item['file']} 的 tools/ 源已变更，请同步 deploy/monitoring-scripts 快照、manifest 与线上",
            )

    def test_unreachable_host_is_never_reported_as_ok(self):
        with mock.patch.object(self.mod.subprocess, "run", side_effect=self._fake_run_factory(fail_host="100.127.82.84")):
            res = self.mod.run_check()
        self.assertFalse(res["ok"])
        self.assertEqual(len(res["unreachable_hosts"]), 1)

    def test_multi_host_probes_concurrent_and_deterministic_order(self):
        import tempfile
        import threading
        barrier = threading.Barrier(4, timeout=5)

        def fake_probe(live_host, paths):
            barrier.wait()
            if live_host == "host-b":
                raise RuntimeError("host-b down")
            if live_host == "host-d":
                return {paths[0]: "0" * 64}
            return {p: next(x["sha256"] for x in items_all if x["live_path"] == p) for p in paths}

        items_all = [
            {"file": f"{h}.sh", "live_host": h, "live_path": f"/opt/{h}.sh", "sha256": "a" * 64}
            for h in ("host-d", "host-b", "host-a", "host-c")
        ]
        with tempfile.TemporaryDirectory() as td:
            mp = Path(td) / "m.json"
            mp.write_text(json.dumps({"scripts": items_all}), encoding="utf-8")
            with mock.patch.object(self.mod, "probe_host", side_effect=fake_probe):
                res = self.mod.run_check(manifest_path=str(mp))
        self.assertFalse(res["ok"])
        self.assertEqual([u["live_host"] for u in res["unreachable_hosts"]], ["host-b"])
        self.assertEqual([d["live_host"] for d in res["drifted"]], ["host-d"])
        self.assertEqual(res["in_sync"], 2)
        self.assertEqual(res["total_selected"], 4)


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

        with mock.patch.object(mod.subprocess, "run", side_effect=fake_run), \
             mock.patch.object(mod, "local_hashes", side_effect=lambda paths: {p: next(x["sha256"] for x in manifest["scripts"] if x["live_path"] == p) for p in paths}):
            res = mod.run_check()
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["unreachable_hosts"], [])
