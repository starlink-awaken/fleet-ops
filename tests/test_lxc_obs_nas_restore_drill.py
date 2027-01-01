"""lxc_obs_nas_restore_drill 判据测试（hermetic 注入假 ssh_run）。"""
import importlib.util
import json
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("drill_test", ROOT / "tools" / "lxc_obs_nas_restore_drill.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

GOOD_DATA = {
    "stamp": "20261231-033004", "sha256": "a" * 64, "configs_files": 11, "grafana_files": 17,
    "alertmanager_files": 3, "grafana_db_integrity": "ok", "prometheus_snapshot_entries": 72,
}


def fake_runner(data=GOOD_DATA, rc=0, leftovers=0):
    def run(cmd, **kw):
        cmd_s = " ".join(cmd)
        if "ls -1 " in cmd_s:
            return SimpleNamespace(returncode=0, stdout="/home/x/b/20261231-033004.tgz\n", stderr="")
        if "bash -s" in cmd_s:
            out = f"DRILL_JSON_START\n{json.dumps(data)}\nDRILL_JSON_END\n" if data is not None else ""
            return SimpleNamespace(returncode=rc, stdout=out, stderr="err" if rc else "")
        if "lxc-bk-restore" in cmd_s:
            return SimpleNamespace(returncode=0, stdout=f"{leftovers}\n", stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="unexpected")
    return run


class RestoreDrillTests(unittest.TestCase):
    def _run(self, **kw):
        with tempfile.TemporaryDirectory() as td:
            rc, rec = mod.run_drill(Path(td), "u@h", "/r", ssh_run=fake_runner(**kw))
            lines = (Path(td) / "lxc-obs-nas-restore-drill.jsonl").read_text().splitlines()
            self.assertEqual(len(lines), 1, "每轮必须写恰好一条回执（含失败）")
            saved = json.loads(lines[-1])
            self.assertEqual(saved["ok"], rec["ok"])
            return rc, rec

    def test_all_criteria_pass(self):
        rc, rec = self._run()
        self.assertEqual(rc, 0, rec)
        self.assertTrue(rec["ok"])
        self.assertTrue(rec["temp_cleaned"])
        self.assertEqual(rec["grafana_db_integrity"], "ok")

    def test_bad_sqlite_integrity_fails(self):
        bad = dict(GOOD_DATA, grafana_db_integrity="corrupt_page_3")
        rc, rec = self._run(data=bad)
        self.assertEqual(rc, 1)
        self.assertFalse(rec["ok"])

    def test_leftover_temp_dir_fails_even_when_inner_checks_pass(self):
        rc, rec = self._run(leftovers=1)
        self.assertEqual(rc, 1, "远端残留临时目录必须判失败，不能假绿")
        self.assertFalse(rec["temp_cleaned"])

    def test_remote_failure_writes_failed_receipt(self):
        rc, rec = self._run(data=None, rc=1)
        self.assertEqual(rc, 1)
        self.assertFalse(rec["ok"])


if __name__ == "__main__":
    unittest.main()
