"""tools/run-selfcheck.sh 的告警载荷契约测试（隔离环境，绝不触碰真实 notify 或状态库）。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parent.parent / "tools" / "run-selfcheck.sh"

_FAKE_OPS_SELFCHECK = """import os, sys
print(os.environ["FAKE_SELFCHECK_JSON"])
"""

_FAKE_NOTIFY = """import json, os, sys
with open(os.environ["FAKE_NOTIFY_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\\n")
"""


class RunSelfcheckWrapperTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        tools = self.home / "Project" / "fleet-ops" / "tools"
        tools.mkdir(parents=True)
        (tools / "ops_selfcheck.py").write_text(_FAKE_OPS_SELFCHECK, encoding="utf-8")
        (tools / "notify.py").write_text(_FAKE_NOTIFY, encoding="utf-8")
        self.notify_log = self.root / "notify-calls.jsonl"

        fake_py = self.root / "fake-python"
        fake_py.write_text(f'#!/bin/sh\nexec {sys.executable} -B "$@"\n', encoding="utf-8")
        fake_py.chmod(0o755)
        self.fake_py = str(fake_py)

    def _run(self, payload: dict) -> list[list[str]]:
        env = {
            **os.environ,
            "HOME": str(self.home),
            "FLEET_OPS_PYTHON": self.fake_py,
            "FAKE_SELFCHECK_JSON": json.dumps(payload, ensure_ascii=False),
            "FAKE_NOTIFY_LOG": str(self.notify_log),
        }
        proc = subprocess.run(["/bin/sh", str(SCRIPT)], env=env, capture_output=True,
                              text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
        lines = self.notify_log.read_text(encoding="utf-8").splitlines() if self.notify_log.exists() else []
        return [json.loads(line) for line in lines]

    def test_verdict_ok_resolves_existing_alert(self):
        calls = self._run({"verdict": "OK", "problems": []})
        self.assertEqual(calls, [["resolve", "--host", "unit-mac-03", "--check", "selfcheck"]])

    def test_issues_extracts_problems_from_json_not_cross_mark(self):
        p1 = "观测面 /api/observe 的 services_registry.items 为空（configured=False）"
        p2 = "真 DOWN 2 个: svc-a, svc-b"
        calls = self._run({"verdict": "ISSUES", "problems": [p1, p2]})
        self.assertEqual(len(calls), 1)
        cmd = calls[0]
        self.assertEqual(cmd[:2], ["send", "--host"])
        self.assertIn("--msg", cmd)
        msg = cmd[cmd.index("--msg") + 1]
        self.assertIn(p1, msg)
        self.assertIn(p2, msg)
        self.assertNotEqual(msg.strip(), "健康自检异常:")

    def test_issues_with_empty_problems_still_has_nonempty_reason(self):
        calls = self._run({"verdict": "ISSUES", "problems": []})
        msg = calls[0][calls[0].index("--msg") + 1]
        self.assertIn("ISSUES", msg)
        self.assertNotEqual(msg.strip(), "健康自检异常:")


if __name__ == "__main__":
    unittest.main()
