"""Unit tests for tailscale_vip_reconcile (read-only; no network/SSH)."""
import importlib.util
import subprocess
import sys
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "tools" / "tailscale_vip_reconcile.py"
spec = importlib.util.spec_from_file_location("vip_reconcile", BIN)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

class VipReconcileTests(unittest.TestCase):
    def test_load_targets_matches_declared_vip_entries(self):
        import tomllib
        cfg = tomllib.loads(mod.REGISTRY.read_text(encoding="utf-8"))
        expected = sum(
            1 for s in cfg.get("service", [])
            if s.get("expose") == "serve" and str(s.get("vip") or "").startswith("svc:")
        )
        targets = mod.load_targets()
        self.assertEqual(len(targets), expected)
        self.assertGreaterEqual(expected, 19, "VIP 目标数异常缩水，先查注册表")
        names = {t["name"] for t in targets}
        self.assertIn("cockpit-home-mac-01", names)
        self.assertIn("aetherforge-control-01", names)
        self.assertIn("genesis-alert-sink", names)
        self.assertTrue(all(t["vip"].startswith("svc:") for t in targets))
        self.assertTrue(all(t["url"].startswith("http://") for t in targets))

    def test_alert_sink_uses_health(self):
        ts = {t["name"]: t for t in mod.load_targets()}
        self.assertTrue(ts["genesis-alert-sink"]["url"].endswith(":9099/health"))

    def test_remote_serve_cmd_for_all_hosts(self):
        for t in mod.load_targets():
            cmd = mod.remote_serve_cmd(t)
            self.assertTrue(cmd[:1] == ["ssh"], t["name"])
            self.assertIn("--service=" + t["vip"], " ".join(cmd))

    def test_remote_serve_cmd_unknown_host(self):
        with self.assertRaises(RuntimeError):
            mod.remote_serve_cmd({"host": "no-such-host", "vip": "svc:x", "vip_port": 80, "local_port": 1})

    def test_cli_help_lists_quiet(self):
        import subprocess
        r = subprocess.run([sys.executable, str(BIN), "--help"], capture_output=True, text=True,
                           timeout=30, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0)
        self.assertIn("--quiet", r.stdout)

    def test_reconcile_retries_after_timeout(self):
        t = mod.load_targets()[0]
        with mock.patch.object(mod, "backend_ready", return_value=(True, "backend-listening")), \
             mock.patch.object(mod.subprocess, "run", side_effect=[subprocess.TimeoutExpired("ssh", 20), mock.Mock(returncode=0, stdout="", stderr="")]) as run, \
             mock.patch.object(mod.time, "sleep"):
            ok, msg = mod.reconcile(t)
        self.assertTrue(ok)
        self.assertEqual(msg, "re-advertised")
        self.assertEqual(run.call_count, 2)

    def test_reconcile_skips_serve_when_backend_down(self):
        t = mod.load_targets()[0]
        with mock.patch.object(mod, "backend_ready", return_value=(False, "backend-down: port closed")) as br, \
             mock.patch.object(mod.subprocess, "run") as run:
            ok, msg = mod.reconcile(t)
        self.assertFalse(ok)
        self.assertIn("skip-serve-readvertise", msg)
        self.assertTrue(br.called)
        run.assert_not_called()

    def test_backend_ready_returns_false_on_closed_port(self):
        t = mod.load_targets()[0]
        with mock.patch.object(mod.subprocess, "run", return_value=mock.Mock(returncode=1, stdout="", stderr="")):
            ok, msg = mod.backend_ready(t)
        self.assertFalse(ok)
        self.assertIn("backend-down", msg)

    def test_probe_timeout_s_only_set_for_declared_services(self):
        ts = {t["name"]: t for t in mod.load_targets()}
        self.assertEqual(ts["doc-backup"]["probe_timeout_s"], 20.0)
        self.assertIsNone(ts["hawkui-fleet"]["probe_timeout_s"])

    def test_main_uses_per_service_probe_timeout(self):
        import tempfile
        fake = {"name": "doc-backup", "host": "unit-ops-01", "vip": "svc:doc-backup",
                "vip_port": 80, "local_port": 18500, "url": "http://doc-backup.example/",
                "probe_timeout_s": 20.0}
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.object(mod, "STATE_DIR", Path(d)), \
             mock.patch.object(mod, "load_targets", return_value=[fake]), \
             mock.patch.object(sys, "argv", ["tailscale_vip_reconcile.py", "--quiet"]), \
             mock.patch.object(mod, "probe", return_value=(200, "")) as p:
            rc = mod.main()
        self.assertEqual(rc, 0)
        self.assertTrue(p.called)
        self.assertEqual(p.call_args.args[1], 20.0)

if __name__ == "__main__":
    unittest.main()
