"""Tests for tools/fleet-task-audit.sh remote failed-unit parser and LAN targeting."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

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


    def test_full_script_executes_under_bash3_and_writes_valid_jsonl(self):
        import shutil
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            bindir = Path(td) / "bin"
            home.mkdir()
            bindir.mkdir()
            (home / ".local/state/fleet-ops").mkdir(parents=True)
            # fake ssh: drain stdin (probe script) and emit deterministic probe JSON
            fake_ssh = bindir / "ssh"
            payload = "{\"failed\": [], \"enabled_custom\": 3, \"cron\": 5}"
            fake_ssh.write_text("#!/bin/sh\ncat >/dev/null 2>/dev/null || true\n" + "echo '" + payload + "'\n")
            fake_ssh.chmod(0o755)
            # isolate state output dir for OUT ($HOME/.local/state/fleet-ops/task-audit.jsonl)
            env = dict(os.environ)
            env["HOME"] = str(home)
            env["FLEET_OPS_REPO"] = str(REPO)
            env["PATH"] = str(bindir) + ":" + env.get("PATH", "/usr/bin:/bin")
            out_file = home / ".local/state/fleet-ops/task-audit.jsonl"
            r = subprocess.run(["/bin/bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, msg=r.stdout[-500:] + "\n" + r.stderr[-500:])
            self.assertNotIn("SyntaxError", r.stderr, msg=r.stderr[:500])
            self.assertNotIn("unbound variable", r.stderr, msg=r.stderr[:500])
            self.assertNotIn("ambiguous redirect", r.stderr, msg=r.stderr[:500])
            lines = [l for l in out_file.read_text().splitlines() if l.strip()]
            rows = [json.loads(l) for l in lines]
            linux = [x for x in rows if x.get("type") == "linux"]
            self.assertEqual(len(linux), 14, msg=str(len(linux)))
            self.assertTrue(all(x["ssh_ok"] for x in linux))
            self.assertTrue(any(x.get("node") == "mbp" for x in rows))
            self.assertIn("Linux 可采集节点: 14 / 14", r.stdout, msg=r.stdout[-600:])

    def test_mbp_failed_launchagents_only_counts_not_running_nonzero(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            bindir = Path(td) / "bin"
            home.mkdir()
            bindir.mkdir()
            (home / ".local/state/fleet-ops").mkdir(parents=True)
            (home / "Library/LaunchAgents").mkdir(parents=True)
            fake_ssh = bindir / "ssh"
            payload = "{\"failed\": [], \"enabled_custom\": 3, \"cron\": 5}"
            fake_ssh.write_text("#!/bin/sh\ncat >/dev/null 2>/dev/null || true\n" + "echo '" + payload + "'\n")
            fake_ssh.chmod(0o755)
            fake_launchctl = bindir / "launchctl"
            sample = (
                "PID\tStatus\tLabel\n"
                "31402\t255\tcom.kos.vip-tunnel\n"
                "93158\t-15\tcom.worldgenesis.obs-hub-exporter\n"
                "72741\t75\tai.hermes.gateway\n"
                "-\t1\tcom.example.crashed\n"
                "-\t-9\tcom.example.killed\n"
                "-\t0\tcom.example.exited-clean\n"
                "-\t0\tcom.apple.something\n"
                "1234\t0\tcom.example.healthy\n"
            )
            fake_launchctl.write_text("#!/bin/sh\ncat <<'EOF'\n" + sample + "EOF\n")
            fake_launchctl.chmod(0o755)
            env = dict(os.environ)
            env["HOME"] = str(home)
            env["FLEET_OPS_REPO"] = str(REPO)
            env["PATH"] = str(bindir) + ":" + env.get("PATH", "/usr/bin:/bin")
            r = subprocess.run(["/bin/bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, msg=r.stdout[-500:] + "\n" + r.stderr[-500:])
            out_file = home / ".local/state/fleet-ops/task-audit.jsonl"
            rows = [json.loads(l) for l in out_file.read_text().splitlines() if l.strip()]
            mbp = [x for x in rows if x.get("node") == "mbp"][-1]
            self.assertEqual(mbp["failed_launchagents"], "com.example.crashed,com.example.killed")


if __name__ == "__main__":
    unittest.main()


class TaskAuditFallbackAndLockTests(unittest.TestCase):
    def _base_env(self, td):
        home = Path(td) / "home"
        bindir = Path(td) / "bin"
        home.mkdir()
        bindir.mkdir()
        (home / ".local/state/fleet-ops").mkdir(parents=True)
        return home, bindir, dict(os.environ, HOME=str(home), FLEET_OPS_REPO=str(REPO),
                                  PATH=str(bindir) + ":" + os.environ.get("PATH", "/usr/bin:/bin"))

    def test_lan_unreachable_falls_back_to_tailnet_ip(self):
        with tempfile.TemporaryDirectory() as td:
            home, bindir, env = self._base_env(td)
            fake_ssh = bindir / "ssh"
            payload = '{"failed": [], "enabled_custom": 2, "cron": 1}'
            fake_ssh.write_text(
                "#!/bin/sh\n"
                "cat >/dev/null 2>/dev/null || true\n"
                "t=\"\"; for a in \"$@\"; do case \"$a\" in *@*) t=\"$a\" ;; esac; done\n"
                "case \"$t\" in *@192.168.77.*) exit 255 ;; esac\n"
                f"echo '{payload}'\n"
            )
            fake_ssh.chmod(0o755)
            r = subprocess.run(["/bin/bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=40, stdin=subprocess.DEVNULL)
            self.assertEqual(r.returncode, 0, msg=r.stdout[-400:] + "\n" + r.stderr[-400:])
            rows = [json.loads(l) for l in (home / ".local/state/fleet-ops/task-audit.jsonl").read_text().splitlines() if l.strip()]
            linux = [x for x in rows if x.get("type") == "linux"]
            self.assertEqual(len(linux), 14, msg=str(len(linux)))
            self.assertTrue(all(x["ssh_ok"] for x in linux), msg=str(linux[:2]))
            self.assertTrue(all(str(x.get("ssh_via_ip", "")).startswith("100.") for x in linux), msg=str(linux[:2]))

    def test_active_lock_skips_without_clobbering_receipt(self):
        with tempfile.TemporaryDirectory() as td:
            home, bindir, env = self._base_env(td)
            lock_dir = home / ".local/state/fleet-ops/task-audit.lock.d"
            lock_dir.mkdir()
            receipt = home / ".local/state/fleet-ops/task-audit.jsonl"
            receipt.write_text('{"sentinel": "keep-me"}\n')
            r = subprocess.run(["/bin/bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("跳过本轮", r.stdout)
            self.assertEqual(receipt.read_text(), '{"sentinel": "keep-me"}\n')
            self.assertTrue(lock_dir.is_dir(), "非本实例持有的锁不得被退出 trap 删除")


class TaskAuditAtomicOutputTests(unittest.TestCase):
    def test_task_audit_jsonl_not_truncated_mid_run(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            home = base / "home"
            bindir = base / "bin"
            frepo = base / "frepo-empty"
            (home / ".local/state/fleet-ops").mkdir(parents=True)
            bindir.mkdir()
            (frepo / "inventory").mkdir(parents=True)
            import shutil
            shutil.copy2(REPO / "inventory" / "hosts.toml", frepo / "inventory" / "hosts.toml")
            out_file = home / ".local/state/fleet-ops/task-audit.jsonl"
            out_file.write_text('{"ts":"old-sentinel","node":"sentinel"}\n')
            marker = base / "ssh-started.marker"
            fake_ssh = bindir / "ssh"
            fake_ssh.write_text(
                "#!/bin/bash\n"
                "if [ ! -f '" + str(marker) + "' ]; then touch '" + str(marker) + "'; /bin/sleep 1; fi\n"
                "cat >/dev/null 2>/dev/null || true\n"
                "echo '{\"failed\": [], \"enabled_custom\": 3, \"cron\": 5}'\n"
            )
            fake_ssh.chmod(0o755)
            wrapper = base / "wrap.sh"
            snap = base / "midrun-snapshot.json"
            wrapper.write_text(
                "#!/bin/bash\n"
                "set -u\n"
                "/bin/bash '" + str(SCRIPT) + "' > '" + str(base / "run.out") + "' 2>&1 &\n"
                "APID=$!\n"
                "for i in $(seq 1 100); do [ -f '" + str(marker) + "' ] && break; /bin/sleep 0.05; done\n"
                "cp '" + str(out_file) + "' '" + str(snap) + "'\n"
                "wait $APID\n"
                "exit $?\n"
            )
            env = dict(os.environ, HOME=str(home), FLEET_OPS_REPO=str(frepo),
                       PATH=f"{bindir}:/usr/bin:/bin")
            r = subprocess.run(["/bin/bash", str(wrapper)], env=env, capture_output=True, text=True,
                               timeout=30, stdin=subprocess.DEVNULL)
            self.assertEqual(r.returncode, 0, r.stderr)
            mid = snap.read_text()
            self.assertIn('"sentinel"', mid,
                          "巡检运行中途不得把正式 task-audit.jsonl 清空暴露给读端")
            final_lines = [json.loads(l) for l in out_file.read_text().splitlines() if l.strip()]
            self.assertTrue(len(final_lines) >= 14)
            self.assertFalse(any(x.get("node") == "sentinel" for x in final_lines))


class TaskAuditAmDriftBlockTests(unittest.TestCase):
    def _run_with_am_rc(self, am_rc):
        import shutil
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            home = base / "home"
            bindir = base / "bin"
            frepo = base / "frepo"
            (home / ".local/state/fleet-ops").mkdir(parents=True)
            bindir.mkdir()
            (frepo / "tools").mkdir(parents=True)
            (frepo / "deploy/alertmanager-config").mkdir(parents=True)
            shutil.copy2(SCRIPT, frepo / "tools" / "fleet-task-audit.sh")
            # 伪造缺失其它脚本路径（targets-drift 走 $HOME 下不存在目录自然跳过）
            stub = frepo / "tools" / "alertmanager_policy_drift.py"
            stub.write_text(f"import sys\nprint('ok' if {am_rc} == 0 else 'fail')\nsys.exit({am_rc})\n")
            (frepo / "deploy/alertmanager-config/alertmanager.snapshot.yml").write_text("route: {}\n")
            fake_ssh = bindir / "ssh"
            fake_ssh.write_text("#!/bin/sh\ncat >/dev/null 2>/dev/null || true\necho '{\"failed\": [], \"enabled_custom\": 3, \"cron\": 5}'\n")
            fake_ssh.chmod(0o755)
            env = dict(os.environ, HOME=str(home), FLEET_OPS_REPO=str(frepo),
                       PATH=str(bindir) + ":/usr/bin:/bin")
            r = subprocess.run(["/bin/bash", str(frepo / "tools" / "fleet-task-audit.sh")],
                               env=env, capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
            self.assertEqual(r.returncode, 0, r.stderr)
            out_file = home / ".local/state/fleet-ops/task-audit.jsonl"
            for line in out_file.read_text().splitlines():
                if line.strip():
                    json.loads(line)
            return r.stdout

    def test_am_policy_drift_ok_reported_cleanly(self):
        self.assertIn("Alertmanager 策略快照漂移: ✅", self._run_with_am_rc(0))

    def test_am_policy_drift_mismatch_reports_warning_without_failing_audit(self):
        out = self._run_with_am_rc(1)
        self.assertIn("Alertmanager 策略快照漂移: ⚠️", out)
