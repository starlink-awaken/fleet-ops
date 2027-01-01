"""discover_services 在 cron 极简 PATH 下定位 lsof/ss 绝对路径的回归测试。"""
import importlib.util
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location("discover_paths_test", ROOT / "tools" / "discover_services.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class DiscoverToolPathTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load()

    def test_lsof_resolved_via_sbin_when_path_lacks_it(self):
        cp = subprocess.CompletedProcess([], 0, "p123\ncpython\nn127.0.0.1:9098\n", "")
        with mock.patch.dict(os.environ, {"PATH": "/nonexistent"}, clear=True), \
             mock.patch.object(shutil, "which", return_value=None), \
             mock.patch.object(os, "access", return_value=True), \
             mock.patch.object(os.path, "isfile", side_effect=lambda p: p == "/usr/sbin/lsof"), \
             mock.patch.object(self.mod.subprocess, "run", return_value=cp) as m_run:
            res = self.mod._scan_lsof()
            self.assertIsNotNone(res)
            self.assertEqual(m_run.call_args.args[0][0], "/usr/sbin/lsof")
            self.assertEqual(res[0]["port"], 9098)

    def test_ss_resolved_via_sbin_when_path_lacks_it(self):
        cp = subprocess.CompletedProcess(
            [], 0, 'LISTEN 0 128 127.0.0.1:9093 0.0.0.0:* users:(("alertmanager",pid=42,fd=3))\n', "")
        with mock.patch.dict(os.environ, {"PATH": "/nonexistent"}, clear=True), \
             mock.patch.object(shutil, "which", return_value=None), \
             mock.patch.object(os, "access", return_value=True), \
             mock.patch.object(os.path, "isfile", side_effect=lambda p: p == "/usr/sbin/ss"), \
             mock.patch.object(self.mod.subprocess, "run", return_value=cp) as m_run:
            res = self.mod._scan_ss()
            self.assertIsNotNone(res)
            self.assertEqual(m_run.call_args.args[0][0], "/usr/sbin/ss")
            self.assertEqual(res[0]["port"], 9093)


if __name__ == "__main__":
    unittest.main()
