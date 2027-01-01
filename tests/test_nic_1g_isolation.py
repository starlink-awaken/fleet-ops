"""tools/test-linux-1g-link.py 自动恢复、看门狗兜底与 dry-run 零副作用契约测试。"""
import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "tools" / "test-linux-1g-link.py"

STUB_ETHTOOL = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

state_p = Path(os.environ["STUB_ETHTOOL_STATE"])
log_p = Path(os.environ["STUB_ETHTOOL_LOG"])
state = json.loads(state_p.read_text())
args = sys.argv[1:]
with log_p.open("a") as f:
    f.write(json.dumps(args) + "\n")

if args and args[0] == "-s":
    # ethtool -s iface autoneg ... [speed ... duplex full]
    i = args.index("autoneg")
    an = args[i + 1]
    state["autoneg"] = an
    if an == "off":
        sp = args[args.index("speed") + 1]
        state["set_speed"] = sp
    state_p.write_text(json.dumps(state))
    sys.exit(0)

# read mode: ethtool iface
autoneg = state["autoneg"]
if autoneg == "on":
    speed = str(state.get("orig_speed", "2500Mb/s")).replace("Mb/s", "") + "Mb/s"
else:
    speed = str(state.get("set_speed", state.get("orig_speed", "2500Mb/s"))).replace("Mb/s", "") + "Mb/s"
link = "yes"
if speed == "1000Mb/s" and state.get("fail_1g"):
    link = "no"
text = f"""Settings for {args[-1]}:
	Supported link modes: 1000baseT/Full 2500baseT/Full
	Auto-negotiation: {autoneg}
	Speed: {speed}
	Duplex: Full
	Link detected: {link}
"""
print(text)
'''


def run_script(args, env):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL, env=env,
    )


class Nic1GIsolationTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.d = Path(self.td.name)
        self.state = self.d / "state.json"
        self.log = self.d / "calls.jsonl"
        self.tool = self.d / "ethtool-stub"
        self.tool.write_text(STUB_ETHTOOL)
        self.tool.chmod(0o755)
        self.bak_root = self.d / "backups"
        self.bak_root.mkdir()

        # local TCP server for real probe_window sockets
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(64)
        self.port = self.srv.getsockname()[1]
        self.stop_srv = False
        def accept_loop():
            self.srv.settimeout(0.5)
            while not self.stop_srv:
                try:
                    conn, _ = self.srv.accept()
                    conn.close()
                except socket.timeout:
                    continue
                except OSError:
                    break
        self.th = threading.Thread(target=accept_loop, daemon=True)
        self.th.start()
        self.addCleanup(self._close_srv)

        self._setup_state(autoneg="on", speed="2500Mb/s", fail_1g=False)

    def _close_srv(self):
        self.stop_srv = True
        try:
            self.srv.close()
        except OSError:
            pass

    def _setup_state(self, autoneg, speed, fail_1g):
        self.state.write_text(json.dumps({"autoneg": autoneg, "orig_speed": speed, "set_speed": speed, "fail_1g": fail_1g}))
        if self.log.exists():
            self.log.unlink()

    def env(self):
        return dict(os.environ, STUB_ETHTOOL_STATE=str(self.state), STUB_ETHTOOL_LOG=str(self.log))

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(l) for l in self.log.read_text().splitlines() if l.strip()]

    def base_args(self):
        return ["--iface", "enp1s0", "--ethtool-bin", str(self.tool),
                "--backup-root", str(self.bak_root), "--probe-host", "127.0.0.1", "--probe-port", str(self.port)]

    def test_dry_run_never_changes_nic(self):
        r = run_script(self.base_args() + ["--dry-run", "--baseline-sec", "0.3"], self.env())
        self.assertEqual(r.returncode, 0, msg=r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["mode"], "dry-run")
        self.assertEqual(out["current"]["speed"], "2500Mb/s")
        self.assertEqual(out["baseline"]["fail"], 0)
        self.assertFalse(any(c and c[0] == "-s" for c in self.calls()))

    def test_full_cycle_restores_and_watchdog_does_not_override(self):
        r = run_script(self.base_args() + ["--hold", "0.5", "--baseline-sec", "0.3"], self.env())
        self.assertEqual(r.returncode, 0, msg=r.stderr + r.stdout)
        out = json.loads(r.stdout)
        self.assertTrue(out["restored"])
        self.assertFalse(out["watchdog_fallback"])
        self.assertEqual(out["after_restore"]["autoneg"], "on")
        self.assertEqual(out["after_restore"]["speed"], "2500Mb/s")
        calls = [c for c in self.calls() if c and c[0] == "-s"]
        self.assertIn(["-s", "enp1s0", "autoneg", "off", "speed", "1000", "duplex", "full"], calls)
        self.assertTrue(any(c[:5] == ["-s", "enp1s0", "autoneg", "on"] or c == ["-s", "enp1s0", "autoneg", "on"] for c in calls))
        self.assertTrue(list(self.bak_root.glob("nic-1g-test-*/ethtool.before.txt")))
        # watchdog exited cleanly; wait a moment to confirm no delayed override
        time.sleep(0.4)
        st = json.loads(self.state.read_text())
        self.assertEqual(st["autoneg"], "on")

    def test_1g_link_failure_restores_original_fixed_speed(self):
        self._setup_state(autoneg="off", speed="10000Mb/s", fail_1g=True)
        r = run_script(self.base_args() + ["--hold", "0.3", "--baseline-sec", "0.3"], self.env())
        self.assertNotEqual(r.returncode, 0)
        st = json.loads(self.state.read_text())
        self.assertEqual(st["autoneg"], "off")
        self.assertEqual(st["set_speed"], "10000")

    def test_already_1g_refuses_without_changes(self):
        self._setup_state(autoneg="on", speed="1000Mb/s", fail_1g=False)
        r = run_script(self.base_args(), self.env())
        self.assertEqual(r.returncode, 2)
        self.assertFalse(any(c and c[0] == "-s" for c in self.calls()))

    def test_watchdog_process_restores_after_parent_crash(self):
        # 模拟父进程挂死/被杀：直接拉起看门狗子进程且原状态为 1G、超时 0.2s、无 flag 文件 → 看门狗须独立恢复原设置
        self._setup_state(autoneg="off", speed="1000Mb/s", fail_1g=False)
        flag = self.d / "restored.flag"
        # use module import to get WATCHDOG_CODE directly
        spec = importlib.util.spec_from_file_location("nic1g_mod", SCRIPT)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        env = self.env()
        subprocess.run(
            [sys.executable, "-c", mod.WATCHDOG_CODE, "0.2", str(flag), str(self.tool), "enp1s0", "on", "2500Mb/s"],
            capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL, env=env,
        )
        st = json.loads(self.state.read_text())
        self.assertEqual(st["autoneg"], "on")
        self.assertTrue(flag.exists())


if __name__ == "__main__":
    unittest.main()
