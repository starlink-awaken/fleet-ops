"""standby_uptime.py 与 service_inventory.py 自报哈希漂移观测测试（hermetic）。"""
import hashlib
import importlib.util
import json
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class StandbyUptimeDriftTests(unittest.TestCase):
    def setUp(self):
        self.mod = _load("standby_uptime_test", "tools/standby_uptime.py")
        self.fake_repo = Path(tempfile.mkdtemp(prefix="su-repo-"))
        self.shas = {}
        for rel in self.mod.TRACKED_REMOTE_FILES:
            p = self.fake_repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(f"content of {rel}".encode())
            self.shas[rel] = hashlib.sha256(p.read_bytes()).hexdigest()

    def _run(self, reported_shas):
        scan_payload = {"nodes_scanned": 29, "nodes_total": 34, "rows": [{"a": 1}], "counts": {"OK": 10}}
        if reported_shas is not False:
            scan_payload["script_shas"] = self.shas if reported_shas is None else reported_shas
        out = json.dumps(scan_payload)
        with mock.patch.object(self.mod, "REPO", self.fake_repo), \
             mock.patch.object(self.mod, "sh", return_value=mock.MagicMock(returncode=0, stdout=out, stderr="")):
            return self.mod.run_once()

    def test_no_drift_and_single_ssh_call(self):
        rec = self._run(None)
        self.assertTrue(rec["ok"])
        self.assertEqual(rec["script_drift"], [])

    def test_drift_lists_mismatched_file(self):
        shas = dict(self.shas)
        shas["inventory/hosts.toml"] = "0" * 64
        rec = self._run(shas)
        self.assertEqual(rec["script_drift"], ["inventory/hosts.toml"])
        self.assertTrue(rec["ok"])

    def test_unknown_when_remote_script_does_not_report_shas(self):
        rec = self._run(False)
        self.assertTrue(rec["ok"])
        self.assertIsNone(rec["script_drift"])


class ServiceInventorySelfShaTests(unittest.TestCase):
    def test_self_shas_matches_disk_files(self):
        si = _load("si_self_sha_test", "tools/service_inventory.py")
        shas = si._self_shas()
        self.assertEqual(set(shas.keys()), set(si.TRACKED_SELF_FILES))
        for rel, h in shas.items():
            self.assertIsNotNone(h)
            self.assertEqual(h, hashlib.sha256((ROOT / rel).read_bytes()).hexdigest())


if __name__ == "__main__":
    unittest.main()
