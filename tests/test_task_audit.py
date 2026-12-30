"""Tests for tools/fleet-task-audit.sh remote failed-unit parser and LAN targeting."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "tools" / "fleet-task-audit.sh"


class TaskAuditParserTests(unittest.TestCase):
    def test_failed_parser_ignores_bullet_and_picks_service_names(self):
        text = SCRIPT.read_text()
        m = re.search(r"REMOTE_SNIP='\n([\s\S]*?)\n'", text)
        self.assertIsNotNone(m)
        snip = m.group(1)
        sample_units = "  ● foo-agent.service loaded failed failed Foo Agent\n  ● bar-backup.service loaded failed failed Bar Backup\n"
        sample_enabled = "  foo-agent.service enabled enabled\n  systemd-networkd.service enabled enabled\n"

        code = (
            "import subprocess, shutil\n"
            "shutil.which = lambda c: '/usr/bin/' + c\n"
            "orig = subprocess.run\n"
            "def fake_run(cmd, **kw):\n"
            "    if cmd and cmd[0] == 'systemctl':\n"
            "        assert '--plain' in cmd and '--no-pager' in cmd\n"
            "    class R: pass\n"
            "    r = R()\n"
            "    if 'list-units' in cmd:\n"
            f"        r.stdout = {sample_units!r}\n"
            "    elif 'list-unit-files' in cmd:\n"
            f"        r.stdout = {sample_enabled!r}\n"
            "    else:\n"
            "        r.stdout = '0 0 * * * /bin/true\\n'\n"
            "    return r\n"
            "subprocess.run = fake_run\n" + snip
        )
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=15)
        self.assertEqual(r.returncode, 0, msg=r.stderr)
        out = json.loads(r.stdout.strip())
        self.assertEqual(out["failed"], ["foo-agent.service", "bar-backup.service"], msg=str(out))

    def test_empty_failed_list_returns_clean_state(self):
        text = SCRIPT.read_text()
        snip = re.search(r"REMOTE_SNIP='\n([\s\S]*?)\n'", text).group(1)
        code = (
            "import subprocess, shutil\n"
            "shutil.which = lambda c: '/usr/bin/' + c\n"
            "def fake_run(cmd, **kw):\n"
            "    class R: pass\n"
            "    r = R(); r.stdout = ''\n"
            "    return r\n"
            "subprocess.run = fake_run\n" + snip
        )
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=15)
        self.assertEqual(r.returncode, 0, msg=r.stderr)
        self.assertEqual(json.loads(r.stdout.strip())["failed"], [])


    def test_missing_crontab_does_not_crash_script(self):
        text = SCRIPT.read_text()
        snip = re.search(r"REMOTE_SNIP='\n([\s\S]*?)\n'", text).group(1)
        code = (
            "import subprocess, shutil, sys\n"
            "def fake_run(cmd, **kw):\n"
            "    if cmd[0] == 'crontab':\n"
            "        raise FileNotFoundError(2, 'No such file', 'crontab')\n"
            "    class R: pass\n"
            "    r = R()\n"
            "    r.stdout = ('  foo.service loaded failed failed Foo\\n' if 'list-units' in cmd else ('  foo.service enabled enabled\\n' if 'list-unit-files' in cmd else ''))\n"
            "    return r\n"
            "subprocess.run = fake_run\n"
            "real_which = shutil.which\n"
            "shutil.which = lambda c: (None if c == 'crontab' else '/usr/bin/' + c)\n"
            + snip
        )
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=15)
        self.assertEqual(r.returncode, 0, msg=r.stderr)
        out = json.loads(r.stdout.strip())
        self.assertEqual(out["failed"], ["foo.service"])
        self.assertEqual(out["cron"], 0)


if __name__ == "__main__":
    unittest.main()
