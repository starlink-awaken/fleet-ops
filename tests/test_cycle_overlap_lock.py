"""tools/cycle.sh hub 分支的单实例防重叠锁契约测试（隔离沙箱，不触真实生产状态）。"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CYCLE_SRC = REPO / "tools" / "cycle.sh"


class CycleOverlapLockTests(unittest.TestCase):
    def _make_sandbox(self, root: Path) -> tuple[Path, Path, Path]:
        home = root / "home"
        repo = root / "repo"
        conf = root / "conf"
        state = root / "state"
        for d in (home, (repo / "tools"), conf, state):
            d.mkdir(parents=True, exist_ok=True)
        (conf / "host").write_text("unit-mac-03\n")
        (conf / "hub").write_text("unit-mac-03\n")
        shutil.copy2(CYCLE_SRC, repo / "tools" / "cycle.sh")

        text = CYCLE_SRC.read_text(encoding="utf-8")
        script_names = set(re.findall(r"tools/([a-zA-Z0-9_]+\.py)", text))
        stub_dir = repo / "tools"
        for name in script_names:
            (stub_dir / name).write_text(
                "import pathlib, sys\n"
                f"p = pathlib.Path({str(state / 'steps.log')!r})\n"
                f"with p.open('a') as f: f.write({name!r} + ' ' + ' '.join(sys.argv[1:2]) + '\\n')\n",
                encoding="utf-8",
            )
        ro_stub = home / ".local/lib/fleet-ops-readonly/unit_endpoint_health.py"
        ro_stub.parent.mkdir(parents=True, exist_ok=True)
        ro_stub.write_text("pass\n", encoding="utf-8")

        env = dict(os.environ)
        env["HOME"] = str(home)
        env["FLEET_OPS_CONFIG"] = str(conf)
        env["FLEET_OPS_STATE"] = str(state)
        return env, conf, state

    def _run(self, root: Path, env, timeout=30) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["/bin/sh", str(root / "repo/tools/cycle.sh")],
            env=env, capture_output=True, text=True, timeout=timeout,
        )

    def test_lock_placed_after_hub_guard_and_before_collect(self):
        text = CYCLE_SRC.read_text(encoding="utf-8")
        guard = text.index("拒绝执行采集/审计")
        lock = text.index("LOCKDIR=")
        collect = text.index('echo "$(stamp) == collect"')
        self.assertTrue(guard < lock < collect, "防重叠锁必须在 hub 角色门禁之后、collect 之前")

    def test_live_fresh_lock_skips_tick_without_running_steps(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env, _conf, state = self._make_sandbox(root)
            lockdir = state / "cycle.lock.d"
            lockdir.mkdir()
            (lockdir / "pid").write_text(f"{os.getpid()} {int(time.time())}\n")
            r = self._run(root, env)
            self.assertEqual(r.returncode, 0, msg=r.stderr)
            self.assertIn("skip", r.stdout)
            self.assertFalse((state / "steps.log").exists(), "重叠跳过时不得执行任何采集/审计步骤")
            self.assertTrue(lockdir.exists(), "不得删除别人持有的有效锁目录")
            self.assertEqual((lockdir / "pid").read_text().split()[0], str(os.getpid()))

    def test_dead_pid_stale_lock_is_replaced_and_cleaned_after_run(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env, _conf, state = self._make_sandbox(root)
            proc = subprocess.Popen([sys.executable, "-c", "pass"])
            dead_pid = proc.pid
            proc.wait()
            lockdir = state / "cycle.lock.d"
            lockdir.mkdir()
            (lockdir / "pid").write_text(f"{dead_pid} {int(time.time())}\n")
            r = self._run(root, env)
            self.assertEqual(r.returncode, 0, msg=r.stdout[-500:] + "\n" + r.stderr[-500:])
            self.assertIn("stale", r.stdout)
            self.assertFalse(lockdir.exists(), "cycle 结束后 trap 必须清理自己的锁目录")
            steps_log = state / "steps.log"
            self.assertTrue(steps_log.exists() and steps_log.read_text().strip(), "接管旧锁后必须真正执行步骤")
            leftovers = list(state.glob(".cycle.lock.stale.*"))
            self.assertEqual(leftovers, [], "墓碑目录必须被清理")

    def test_hung_lock_older_than_max_age_is_replaced(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env, _conf, state = self._make_sandbox(root)
            lockdir = state / "cycle.lock.d"
            lockdir.mkdir()
            old_ts = int(time.time()) - 4000
            (lockdir / "pid").write_text(f"{os.getpid()} {old_ts}\n")
            r = self._run(root, env)
            self.assertEqual(r.returncode, 0, msg=r.stdout[-500:] + "\n" + r.stderr[-500:])
            self.assertIn("stale/hung", r.stdout)
            self.assertFalse(lockdir.exists(), "退出后锁目录必须释放")


if __name__ == "__main__":
    unittest.main()
