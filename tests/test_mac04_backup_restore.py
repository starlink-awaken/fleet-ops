"""mac-04 本地备份脚本与真实恢复演练脚本的回归测试（hermetic，桩进程模拟 prometheus/grafana）。"""
import ast
import importlib.util
import json
import os
import sqlite3
import subprocess
import tarfile
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "deploy" / "monitoring-scripts"

PROM_STUB = """#!/usr/bin/env python3
import http.server, os, sys
from urllib.parse import urlparse, parse_qs
addr = [a.split('=', 1)[1] for a in sys.argv if a.startswith('--web.listen-address=')][0]
host, port = addr.rsplit(':', 1)
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        u = urlparse(self.path)
        if u.path == '/-/healthy':
            body = b'OK'
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if u.path == '/api/v1/query':
            q = parse_qs(u.query)
            res = [{"metric": {}, "value": [1700000000, "5"]}] if ('time' in q and not os.environ.get('PROM_STUB_EMPTY')) else []
            import json
            body = json.dumps({"status": "success", "data": {"resultType": "vector", "result": res}}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()
    def log_message(self, *args):
        pass
http.server.ThreadingHTTPServer((host, int(port)), H).serve_forever()
"""

GF_STUB = """#!/usr/bin/env python3
import http.server, os
port = int(os.environ['GF_SERVER_HTTP_PORT'])
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith('/api/health'):
            body = b'{"database":"ok"}'
        elif self.path.startswith('/login'):
            body = b'<html>login</html>'
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *args):
        pass
http.server.ThreadingHTTPServer(('127.0.0.1', port), H).serve_forever()
"""


def _load_backup_module():
    spec = importlib.util.spec_from_file_location("mac04_backup", SCRIPTS / "backup.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class BackupHelpersTests(unittest.TestCase):
    def test_py39_compatible_syntax(self):
        src = (SCRIPTS / "backup.py").read_text(encoding="utf-8")
        ast.parse(src, feature_version=(3, 9))

    def test_atomic_tar_leaves_no_partial_file_on_failure(self):
        mod = _load_backup_module()
        with tempfile.TemporaryDirectory() as td:
            def boom(t):
                mod._add_bytes(t, "a.txt", b"hello")
                raise RuntimeError("simulated failure")
            with self.assertRaises(RuntimeError):
                mod._write_tar_atomic(td, "out.tar.gz", boom)
            self.assertEqual(list(Path(td).iterdir()), [])

    def test_read_fallback_to_sshd_on_permission_error(self):
        from unittest import mock
        mod = _load_backup_module()
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "cfg.yaml"
            p.write_text("api_key: local\n", encoding="utf-8")
            calls = []
            orig_isfile = os.path.isfile

            def fake_isfile(x):
                if x == mod.SSH_KEY:
                    return True
                return orig_isfile(x)

            def fake_run(cmd, **kw):
                calls.append(cmd)
                return mod.subprocess.CompletedProcess(cmd, 0, b"api_key: remote\n", b"")

            with mock.patch("os.path.isfile", side_effect=fake_isfile), \
                 mock.patch("subprocess.run", side_effect=fake_run):
                self.assertEqual(mod._read_bytes_with_fallback(str(p)), b"api_key: local\n")
                self.assertEqual(calls, [])
                self.assertEqual(mod._read_bytes_with_fallback(str(p) + ".missing"),
                                 b"api_key: remote\n")
                self.assertEqual(len(calls), 1)
                with self.assertRaises(FileNotFoundError):
                    mod._read_bytes_with_fallback(str(p) + ".missing2", allow_ssh=False)


class RestoreDrillTests(unittest.TestCase):
    def _make_fixture(self, td, corrupt_db=False):
        mon = Path(td) / "mon"
        bd = mon / "backups" / "20261231-030000"
        bd.mkdir(parents=True)
        snap = Path(td) / "snap" / "prometheus-snapshot" / "01TESTBLOCK"
        snap.mkdir(parents=True)
        (snap / "meta.json").write_text(
            json.dumps({"minTime": 1699990000000, "maxTime": 1700003600000}), encoding="utf-8")
        (snap / "chunks").mkdir()
        with tarfile.open(bd / "prometheus-snapshot.tar.gz", "w:gz") as t:
            t.add(snap.parent, arcname="prometheus-snapshot")

        if corrupt_db:
            (Path(td) / "grafana.db").write_bytes(b"not a sqlite database at all, broken bytes")
        else:
            conn = sqlite3.connect(str(Path(td) / "grafana.db"))
            conn.execute("CREATE TABLE dashboard (id INTEGER PRIMARY KEY)")
            conn.commit()
            conn.close()
        with tarfile.open(bd / "grafana.tar.gz", "w:gz") as t:
            t.add(str(Path(td) / "grafana.db"), arcname="grafana.db")

        (Path(td) / "chunks").mkdir()
        (Path(td) / "chunks" / "c1").write_bytes(b"x")
        with tarfile.open(bd / "loki-data.tar.gz", "w:gz") as t:
            t.add(str(Path(td) / "chunks"), arcname="loki-data/chunks")

        pbin = mon / "prometheus" / "prometheus"
        pbin.parent.mkdir(parents=True, exist_ok=True)
        pbin.write_text(PROM_STUB, encoding="utf-8")
        pbin.chmod(0o755)
        gbin = mon / "grafana-12.4.2" / "bin" / "grafana"
        gbin.parent.mkdir(parents=True, exist_ok=True)
        gbin.write_text(GF_STUB, encoding="utf-8")
        gbin.chmod(0o755)
        return mon

    def _env(self, mon, **extra):
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
               "HOME": str(mon.parent), "RESTORE_BASE_DIR": str(mon)}
        env.update(extra)
        return env

    def test_valid_backup_passes_and_scheduled_writes_ok_json(self):
        with tempfile.TemporaryDirectory() as td:
            mon = self._make_fixture(td)
            r = subprocess.run(["bash", str(SCRIPTS / "restore_real.sh")],
                               env=self._env(mon), capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, f"{r.stdout}\n{r.stderr}")
            self.assertIn("prom_ok=yes grafana_ok=yes", r.stdout)
            self.assertIn("series_count=5.0", r.stdout)

            r2 = subprocess.run(["bash", str(SCRIPTS / "restore_drill_scheduled.sh")],
                                env=self._env(mon), capture_output=True, text=True, timeout=60)
            self.assertEqual(r2.returncode, 0, f"{r2.stdout}\n{r2.stderr}")
            latest = json.loads((mon / "restore-drills" / "latest.json").read_text())
            self.assertTrue(latest["ok"])

    def test_empty_restored_series_fails_and_propagates_nonzero_exit(self):
        with tempfile.TemporaryDirectory() as td:
            mon = self._make_fixture(td)
            env = self._env(mon, PROM_STUB_EMPTY="1")
            r = subprocess.run(["bash", str(SCRIPTS / "restore_real.sh")],
                               env=env, capture_output=True, text=True, timeout=60)
            self.assertNotEqual(r.returncode, 0, r.stdout)
            self.assertIn("prom_ok=no", r.stdout)

            r2 = subprocess.run(["bash", str(SCRIPTS / "restore_drill_scheduled.sh")],
                                env=env, capture_output=True, text=True, timeout=60)
            self.assertNotEqual(r2.returncode, 0, r2.stdout)
            latest = json.loads((mon / "restore-drills" / "latest.json").read_text())
            self.assertFalse(latest["ok"])

    def test_corrupt_grafana_db_fails_fast(self):
        with tempfile.TemporaryDirectory() as td:
            mon = self._make_fixture(td, corrupt_db=True)
            r = subprocess.run(["bash", str(SCRIPTS / "restore_real.sh")],
                               env=self._env(mon), capture_output=True, text=True, timeout=60)
            self.assertNotEqual(r.returncode, 0, r.stdout)
            self.assertIn("db_integrity_ok=0", r.stdout)
            self.assertIn("grafana_ok=no", r.stdout)


if __name__ == "__main__":
    unittest.main()
