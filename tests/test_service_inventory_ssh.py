"""service_inventory.ssh_run 身份文件与首次主机密钥策略契约测试。"""
import importlib.util
import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


def _load():
    spec = importlib.util.spec_from_file_location("service_inventory_ssh_test", ROOT / "tools" / "service_inventory.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ServiceInventorySshTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load()

    def _capture_cmd(self, env):
        cp = subprocess.CompletedProcess([], 0, "{}", "")
        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(self.mod.subprocess, "run", return_value=cp) as m_run:
            rc, out, err = self.mod.ssh_run("100.127.82.84", "echo hi", user="ops", timeout=12)
            self.assertEqual(rc, 0)
            return m_run.call_args.args[0], m_run.call_args.kwargs

    def test_uses_fleet_ssh_identity_when_set(self):
        cmd, kw = self._capture_cmd({"FLEET_SSH_IDENTITY": "$HOME/.ssh/id_ed25519_standby"})
        self.assertIn("-i", cmd)
        self.assertEqual(cmd[cmd.index("-i") + 1], os.path.expanduser("$HOME/.ssh/id_ed25519_standby"))
        self.assertIn("IdentitiesOnly=yes", cmd)
        self.assertIn("StrictHostKeyChecking=accept-new", cmd)
        self.assertIn("ops@100.127.82.84", cmd)
        self.assertEqual(kw["timeout"], 12)

    def test_no_identity_flag_when_env_unset(self):
        cmd, _ = self._capture_cmd({})
        self.assertNotIn("-i", cmd)
        self.assertIn("StrictHostKeyChecking=accept-new", cmd)


if __name__ == "__main__":
    unittest.main()

class ServiceInventoryExpandVarsTest(unittest.TestCase):
    def test_literal_home_env_var_expanded(self):
        mod = _load()
        cp = subprocess.CompletedProcess([], 0, "{}", "")
        with mock.patch.dict(os.environ, {"HOME": "/Users/testu", "FLEET_SSH_IDENTITY": "$HOME/.ssh/k"}, clear=True), \
             mock.patch.object(mod.subprocess, "run", return_value=cp) as m_run:
            mod.ssh_run("1.2.3.4", "echo", user="ops", timeout=10)
            cmd = m_run.call_args.args[0]
            self.assertEqual(cmd[cmd.index("-i") + 1], "/Users/testu/.ssh/k")


class ServiceInventoryAtomicWriteTest(unittest.TestCase):
    def test_atomic_write_roundtrip_no_tmp_left(self):
        import tempfile
        mod = _load()
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            out = mod._write_inventory_state(state, {"ok": True, "counts": {"OK": 3}})
            self.assertTrue(out.exists())
            self.assertFalse((state / ".service-inventory.json.tmp").exists())
            import json
            self.assertEqual(json.loads(out.read_text())["counts"]["OK"], 3)
