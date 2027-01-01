import hashlib
import json
import os
import shlex
import sqlite3
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "tools" / "fleet-offsite-verify.sh"

FAKE_SSH_PY = r"""
import hashlib, os, sqlite3, subprocess, sys

root = os.environ["FAKE_NAS_ROOT"]
args = sys.argv[1:]
while args and args[0] == "-o":
    args = args[2:]
args = args[1:]
if not args:
    sys.exit(1)

if args[0] == "python3" and len(args) >= 3 and args[1] == "-":
    sys.stdin.read()
    p = os.path.join(root, args[2].lstrip("/"))
    if not os.path.exists(p):
        print("MISSING")
        sys.exit(0)
    with open(p, "rb") as f:
        data = f.read()
    h = hashlib.sha256(data).hexdigest()
    try:
        c = sqlite3.connect("file:" + p + "?mode=ro", uri=True)
        chk = c.execute("PRAGMA integrity_check").fetchone()[0]
        c.close()
    except Exception:
        print("DB_ERR " + h + " " + str(len(data)))
        sys.exit(0)
    print(str(chk) + " " + h + " " + str(len(data)))
    sys.exit(0)

cmd = " ".join(args)
if cmd.startswith("python3 -c "):
    print(os.environ.get("FAKE_TSDB_VERIFY", "0 3 3"))
    sys.exit(0)

rewritten = cmd.replace("/volume1/", os.path.join(root, "volume1/"))
r = subprocess.run(["/bin/sh", "-c", rewritten])
sys.exit(r.returncode)
"""


class OffsiteVerifyTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        base = Path(self.td.name)
        self.home = base / "home"
        self.nas = base / "nas"
        self.bin = base / "bin"
        for d in (self.home / ".local/state/prometheus-backup", self.home / ".local/state/grafana-backup", self.nas, self.bin):
            d.mkdir(parents=True)
        ssh = self.bin / "ssh"
        ssh.write_text('#!/bin/sh\nexec python3 "$FAKE_SSH_PY" "$@"\n', encoding="utf-8")
        ssh.chmod(0o755)
        sha_shim = self.bin / "sha256sum"
        sha_shim.write_text(
            '#!/usr/bin/env python3\nimport hashlib, sys\n'
            'for p in sys.argv[1:]:\n'
            '    h = hashlib.sha256(open(p, "rb").read()).hexdigest()\n'
            '    print(h + "  " + p)\n',
            encoding="utf-8",
        )
        sha_shim.chmod(0o755)
        stat_shim = self.bin / "stat"
        stat_shim.write_text(
            '#!/usr/bin/env python3\n'
            'import os, sys\n'
            'args = sys.argv[1:]\n'
            'if args and args[0] == "-c%s": args = args[1:]\n'
            'for p in args:\n'
            '    if os.path.exists(p): print(os.path.getsize(p))\n',
            encoding="utf-8",
        )
        stat_shim.chmod(0o755)
        self.ssh_py = base / "fake_ssh.py"
        self.ssh_py.write_text(FAKE_SSH_PY, encoding="utf-8")
        self.log = self.home / "out" / "offsite-verify.jsonl"
        self.tsdb_dir = "/volume1/backups/office/prometheus-tsdb"
        self.graf_dir = "/volume1/backups/office/grafana-offsite"

    def env(self, **extra):
        e = {
            "PATH": str(self.bin) + ":" + os.environ.get("PATH", ""),
            "HOME": str(self.home),
            "FAKE_NAS_ROOT": str(self.nas),
            "FAKE_SSH_PY": str(self.ssh_py),
            "OFFSITE_LOG": str(self.log),
            "OFFSITE_TSDB_DIR": self.tsdb_dir,
            "OFFSITE_GRAF_DIR": self.graf_dir,
        }
        e.update(extra)
        return e

    def make_sqlite(self, path: Path, tag: str):
        con = sqlite3.connect(str(path))
        con.execute("CREATE TABLE t (k TEXT)")
        con.execute("INSERT INTO t VALUES (?)", (tag,))
        con.commit()
        con.close()

    def seed(self, age_h=1.0, gtag="local-graf"):
        stamp = (datetime.now(timezone.utc) - timedelta(hours=age_h)).strftime("%Y%m%dT%H%M%SZ")
        tname = f"tsdb-{stamp}.tar.gz"
        gname = f"grafana-{stamp}.db"
        l_t = self.home / ".local/state/prometheus-backup" / tname
        l_g = self.home / ".local/state/grafana-backup" / gname
        l_t.write_bytes(b"tsdb-payload-" + stamp.encode())
        self.make_sqlite(l_g, gtag)
        r_t = self.nas / self.tsdb_dir.lstrip("/") / tname
        r_g = self.nas / self.graf_dir.lstrip("/") / gname
        r_t.parent.mkdir(parents=True, exist_ok=True)
        r_g.parent.mkdir(parents=True, exist_ok=True)
        r_t.write_bytes(l_t.read_bytes())
        r_g.write_bytes(l_g.read_bytes())
        # Make NAS mtime misleading (brand new) so tests prove stamp-based freshness
        now = time.time()
        os.utime(r_t, (now, now))
        return tname, gname

    def run_script(self, **extra_env):
        r = subprocess.run(["bash", str(SCRIPT)], env=self.env(**extra_env), capture_output=True, text=True, timeout=60)
        rows = [json.loads(l) for l in self.log.read_text(encoding="utf-8").splitlines()] if self.log.exists() else []
        return r, {row["item"]: row for row in rows}

    def test_all_ok_three_of_three(self):
        self.seed(age_h=2)
        r, by = self.run_script()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(by["summary"]["status"], "ok")
        for item in ("nas-tsdb", "nas-grafana", "nas-freshness"):
            self.assertEqual(by[item]["status"], "ok", by[item])

    def test_missing_same_name_stamp_fails_even_if_other_remote_archive_exists(self):
        tname, _ = self.seed(age_h=2)
        r, by = self.run_script()
        self.assertEqual(r.returncode, 0)
        self.log.unlink()
        # NAS lacks local same-name stamp, only has an older archive
        rpath = self.nas / self.tsdb_dir.lstrip("/") / tname
        rpath.unlink()
        older = rpath.with_name("tsdb-20200101T000000Z.tar.gz")
        older.write_bytes(b"old")
        r, by = self.run_script()
        self.assertEqual(r.returncode, 1)
        self.assertEqual(by["nas-tsdb"]["status"], "fail")
        self.assertIn("缺少与本机最新同名归档", by["nas-tsdb"]["detail"])
        self.assertEqual(by["summary"]["status"], "fail")

    def test_tsdb_sha_mismatch_fails(self):
        tname, _ = self.seed(age_h=1)
        rpath = self.nas / self.tsdb_dir.lstrip("/") / tname
        orig = rpath.read_bytes()
        rpath.write_bytes(bytes([orig[0] ^ 0xFF]) + orig[1:])
        r, by = self.run_script()
        self.assertEqual(r.returncode, 1)
        self.assertIn("sha_match=0", by["nas-tsdb"]["detail"])

    def test_tsdb_bad_tar_or_incomplete_blocks_fail(self):
        self.seed(age_h=1)
        for verify in ("1 3 0", "0 3 2"):
            self.log.unlink(missing_ok=True)
            r, by = self.run_script(FAKE_TSDB_VERIFY=verify)
            self.assertEqual(r.returncode, 1, verify)
            self.assertEqual(by["nas-tsdb"]["status"], "fail")

    def test_grafana_corrupt_or_missing_on_nas_fails(self):
        _, gname = self.seed(age_h=1)
        rpath = self.nas / self.graf_dir.lstrip("/") / gname
        rpath.write_bytes(b"not a sqlite database at all........")
        r, by = self.run_script()
        self.assertEqual(r.returncode, 1)
        self.assertEqual(by["nas-grafana"]["status"], "fail")
        self.log.unlink()
        rpath.unlink()
        r, by = self.run_script()
        self.assertEqual(r.returncode, 1)
        self.assertIn("MISSING", by["nas-grafana"]["detail"])

    def test_stale_stamp_warn_uses_filename_not_mtime(self):
        self.seed(age_h=50)
        r, by = self.run_script()
        self.assertEqual(r.returncode, 0)
        self.assertEqual(by["nas-freshness"]["status"], "warn")
        self.assertEqual(by["summary"]["status"], "ok")

    def test_unparseable_remote_latest_fails_freshness(self):
        self.seed(age_h=1)
        (self.nas / self.tsdb_dir.lstrip("/") / "tsdb-badname.tar.gz").write_bytes(b"x")
        r, by = self.run_script()
        self.assertEqual(r.returncode, 1, by)
        self.assertEqual(by["nas-freshness"]["status"], "fail")

    def test_missing_local_files_fail(self):
        r, by = self.run_script()
        self.assertEqual(r.returncode, 3)
        self.assertEqual(by["nas-tsdb"]["status"], "fail")
        self.assertEqual(by["nas-grafana"]["status"], "fail")
        self.assertEqual(by["summary"]["status"], "fail")


if __name__ == "__main__":
    unittest.main()
