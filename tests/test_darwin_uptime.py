import ast
import os
from pathlib import Path
import subprocess
import unittest

SOURCE = Path(__file__).resolve().parents[1] / "tools" / "collect.py"
PROBE = next(
    ast.literal_eval(node.value)
    for node in ast.parse(SOURCE.read_text()).body
    if isinstance(node, ast.Assign)
    and any(isinstance(name, ast.Name) and name.id == "PROBE" for name in node.targets)
)


class DarwinUptimeTests(unittest.TestCase):
    def run_probe(self, boot_info, now="1795768513"):
        lines = PROBE.splitlines()
        start = next(i for i, line in enumerate(lines) if 'echo "mem_free_pct=' in line)
        end = next(i for i in range(start + 1, len(lines)) if 'echo "disk_pct=' in lines[i])
        stanza = "\n".join(lines[start + 1 : end])
        shell = (
            'sysctl() { printf "%s\\n" "$BOOT_INFO"; }\n'
            'date() { printf "%s\\n" "$NOW"; }\n'
            + stanza
        )
        return subprocess.run(
            ["/bin/sh", "-c", shell],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
            env={**os.environ, "BOOT_INFO": boot_info, "NOW": now},
        ).stdout

    def test_uses_seconds_field_and_ignores_microseconds(self):
        result = self.run_probe("{ sec = 1795166992, usec = 339416 } Fri Nov 20 17:29:52 2026")
        self.assertEqual(result, "uptime_s=601521\n")

    def test_valid_zero_uptime(self):
        self.assertEqual(self.run_probe("{sec=1795768513,usec=0}"), "uptime_s=0\n")

    def test_omits_unavailable_invalid_or_future_boot_times(self):
        for boot_info in (
            "", "{ usec = 339416 }", "{ sec = invalid, usec = 339416 }",
            "{ sec = 0, usec = 0 }", "{ sec = 1795768514, usec = 0 }",
            "{ sec = 1795166992, broken }", "{ sec = 1795166992000, usec = 0 }",
        ):
            with self.subTest(boot_info=boot_info):
                self.assertEqual(self.run_probe(boot_info), "")

    def test_omits_invalid_wall_clock(self):
        for now in ("", "invalid", "08", "1795166991"):
            with self.subTest(now=now):
                self.assertEqual(self.run_probe("{ sec = 1795166992, usec = 0 }", now=now), "")
