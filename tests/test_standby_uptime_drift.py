"""standby_uptime.py 备用机脚本/清单漂移观测字段测试（hermetic）。"""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location("standby_uptime_test", ROOT / "tools" / "standby_uptime.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class StandbyUptimeDriftTests(unittest.TestCase):
    def setUp(self):
        self.mod = _load()
        self.fake_repo = Path(tempfile.mkdtemp(prefix="su-repo-"))
        self.shas = {}
        import hashlib
        for rel in self.mod.TRACKED_REMOTE_FILES:
            p = self.fake_repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(f"content of {rel}".encode())
            self.shas[rel] = hashlib.sha256(p.read_bytes()).hexdigest()

    def _run(self, remote_shas):
        scan_out = json.dumps({"nodes_scanned": 29, "nodes_total": 34, "rows": [{"a": 1}], "counts": {"OK": 10}})
        sha_out = "".join(f"{h}  {rel}\n" for rel, h in (remote_shas or {}).items())
        def fake_sh(cmd, timeout=600):
            s = " ".join(cmd) if isinstance(cmd, list) else cmd
            if "shasum" in s:
                if remote_shas is None:
                    return mock.MagicMock(returncode=1, stdout="", stderr="timeout")
                return mock.MagicMock(returncode=0, stdout=sha_out, stderr="")
            return mock.MagicMock(returncode=0, stdout=scan_out, stderr="")
        with mock.patch.object(self.mod, "REPO", self.fake_repo), \
             mock.patch.object(self.mod, "sh", side_effect=fake_sh):
            return self.mod.run_once()

    def test_no_drift_when_remote_matches(self):
        rec = self._run(dict(self.shas))
        self.assertTrue(rec["ok"])
        self.assertEqual(rec["script_drift"], [])

    def test_drift_lists_mismatched_file(self):
        shas = dict(self.shas)
        shas["inventory/hosts.toml"] = "0" * 64
        rec = self._run(shas)
        self.assertEqual(rec["script_drift"], ["inventory/hosts.toml"])

    def test_unknown_drift_when_probe_fails_keeps_scan_result(self):
        rec = self._run(None)
        self.assertTrue(rec["ok"])
        self.assertIsNone(rec["script_drift"])


if __name__ == "__main__":
    unittest.main()
