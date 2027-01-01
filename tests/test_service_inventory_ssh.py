"""service_inventory.ssh_run 身份文件与首次主机密钥策略契约测试。"""
import importlib.util
import os
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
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


class ServiceInventoryViaFallbackTests(unittest.TestCase):
    def test_ssh_config_flag_placed_before_options_and_remote_last(self):
        mod = _load()
        cp = subprocess.CompletedProcess([], 0, "{}", "")
        with mock.patch.object(mod.subprocess, "run", return_value=cp) as m_run:
            mod.ssh_run("cid", "echo hi", user="root", ssh_config="/tmp/cfg.fleet", timeout=10)
            argv = m_run.call_args.args[0]
            self.assertEqual(argv[:3], ["ssh", "-F", "/tmp/cfg.fleet"])
            self.assertEqual(argv[-1], "echo hi")

    def test_fallback_uses_alias_and_config_only_when_direct_fails(self):
        mod = _load()
        meta = {"reach": "via", "via": "exec-host-01"}
        with mock.patch.object(mod, "REPO", ROOT), \
             mock.patch.object(mod, "discover_on") as m_disc:
            m_disc.side_effect = [{"ok": False, "error": "timeout"}, {"ok": True, "services": []}]
            r = mod._discover_with_via_fallback("100.105.210.103", "vm-browser-01", "root", False, meta)
            self.assertTrue(r.get("ok"))
            self.assertEqual(m_disc.call_count, 2)
            self.assertEqual(m_disc.call_args_list[1].args[0], "vm-browser-01")
            self.assertIsNone(m_disc.call_args_list[1].kwargs.get("ssh_config"))

            m_disc.reset_mock()
            m_disc.side_effect = None
            m_disc.return_value = {"ok": True, "services": []}
            mod._discover_with_via_fallback("100.112.151.95", "vm-code-01", "root", False, meta)
            self.assertEqual(m_disc.call_count, 1, "直连已通的主机不应触发跳板回退")
