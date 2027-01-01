"""本地 -L 隧道守护对监听进程身份校验的行为级测试（hermetic，mock lsof/ps/nc/ssh/kill）。"""
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAC_SH = ROOT / "tools" / "mac04_nodeexporter_tunnel_keepalive.sh"
LXC_SH = ROOT / "tools" / "lxc_nodeexporter_tunnel_keepalive.sh"

MOCK_CODE = r"""#!/usr/bin/env python3
import os, re, sys
from pathlib import Path
st = Path(os.environ["FAKE_ST"])
mode = sys.argv[0].rsplit("/", 1)[-1]
args = sys.argv[1:]
if mode == "lsof":
    port = next((re.search(r"TCP:(\d+)", a).group(1) for a in args if re.search(r"TCP:(\d+)", a)), "")
    pf = st / f"pid.{port}"
    if pf.exists():
        sys.stdout.write(pf.read_text())
    sys.exit(0)
if mode == "ps":
    pid = args[args.index("-p") + 1] if "-p" in args else ""
    f = st / f"args.{pid}"
    if f.exists():
        sys.stdout.write(f.read_text() + "\n")
    sys.exit(0)
if mode == "nc":
    import time
    port = next((a for a in reversed(args) if a.isdigit()), "")
    for _ in range(60):
        if (st / f"up.{port}").exists():
            sys.exit(0)
        time.sleep(0.02)
    sys.exit(1)
if mode == "ssh":
    lp_arg = args[args.index("-L") + 1] if "-L" in args else ""
    port = lp_arg.split(":")[1] if ":" in lp_arg else ""
    if port:
        (st / f"up.{port}").write_text("1")
    with open(st / "ssh_calls.log", "a") as fh:
        fh.write(" ".join(args) + "\n")
    sys.exit(0)
if mode == "kill":
    (st / "kill_called").write_text("1")
    sys.exit(0)
sys.exit(0)
"""


class TunnelKeepaliveBehaviorTests(unittest.TestCase):
    def _run_script(self, script_path: Path, setup_fn):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            fakebin = base / "bin"
            fakebin.mkdir()
            st = base / "state"
            st.mkdir()
            home = base / "home"
            home.mkdir()
            for name in ("lsof", "ps", "nc", "ssh", "kill"):
                p = fakebin / name
                p.write_text(MOCK_CODE, encoding="utf-8")
                p.chmod(0o755)
            (fakebin / "sleep").write_text("#!/bin/sh\n/bin/sleep 0.1\n", encoding="utf-8")
            (fakebin / "sleep").chmod(0o755)

            raw = script_path.read_text(encoding="utf-8")
            lines = [l for l in raw.splitlines() if not l.startswith("PATH=")]
            body = "\n".join(lines).replace("/usr/bin/ssh", str(fakebin / "ssh")) + "\n"
            script_copy = base / script_path.name
            script_copy.write_text(body, encoding="utf-8")
            script_copy.chmod(0o755)

            env = dict(os.environ, HOME=str(home), PATH=f"{fakebin}:/usr/bin:/bin", FAKE_ST=str(st))
            setup_fn(st)
            r = subprocess.run(["/bin/sh", str(script_copy)], env=env, capture_output=True, text=True, timeout=20)
            calls = (st / "ssh_calls.log").read_text() if (st / "ssh_calls.log").exists() else ""
            killed = (st / "kill_called").exists()
            return r.returncode, calls, killed, r.stderr

    def test_mac_exact_matching_listener_ok_and_wrong_forward_port_not_ok(self):
        def ok_setup(st):
            (st / "pid.19104").write_text("2001\n")
            (st / "args.2001").write_text("/usr/bin/ssh -N -L 127.0.0.1:19104:127.0.0.1:19100 xiamingxing@100.106.3.109\n")
            (st / "up.19104").write_text("1")
        rc, calls, killed, _ = self._run_script(MAC_SH, ok_setup)
        self.assertEqual(rc, 0)
        self.assertEqual(calls, "", "已有健康隧道不应重复拉起 ssh")
        self.assertFalse(killed)

        def wrong_port(st):
            (st / "pid.19104").write_text("2002\n")
            (st / "args.2002").write_text("/usr/bin/ssh -N -L 127.0.0.1:19104:127.0.0.1:9999 xiamingxing@100.106.3.109\n")
        rc_bad, calls_bad, killed_bad, _ = self._run_script(MAC_SH, wrong_port)
        self.assertEqual(rc_bad, 1, "同端口但转发目标端口不对也是错配，不可当健康")
        self.assertEqual(calls_bad, "")
        self.assertFalse(killed_bad)

    def test_mac_foreign_port_never_killed_never_spawned_and_free_port_spawns(self):
        def foreign(st):
            (st / "pid.19104").write_text("3001\n")
            (st / "args.3001").write_text("python3 -m http.server 19104\n")
            (st / "up.19104").write_text("1")
        rc, calls, killed, err = self._run_script(MAC_SH, foreign)
        self.assertEqual(rc, 1)
        self.assertEqual(calls, "")
        self.assertFalse(killed)
        self.assertIn("unexpected listener", err)

        rc2, calls2, killed2, _ = self._run_script(MAC_SH, lambda st: None)
        self.assertEqual(rc2, 0)
        self.assertIn("-L 127.0.0.1:19104:127.0.0.1:19100", calls2)
        self.assertFalse(killed2)

    def test_lxc_all7_healthy_ok_and_foreign_port_safety(self):
        specs = [
            (19105, "root@100.124.26.48"), (19106, "root@100.120.125.119"),
            (19107, "root@100.74.71.119"), (19108, "root@100.102.71.17"),
            (19109, "root@100.84.129.26"), (19110, "root@100.105.22.93"),
            (19111, "root@100.72.90.8"),
        ]
        def ok7(st):
            for i, (port, target) in enumerate(specs, start=100):
                pid = str(3000 + i)
                (st / f"pid.{port}").write_text(pid + "\n")
                (st / f"args.{pid}").write_text(f"/usr/bin/ssh -N -L 127.0.0.1:{port}:127.0.0.1:9100 {target}\n")
                (st / f"up.{port}").write_text("1")
        rc, calls, _, _ = self._run_script(LXC_SH, ok7)
        self.assertEqual(rc, 0, f"7 端口健康监听应全 ok: calls={calls}")
        self.assertEqual(calls, "")

        def one_foreign(st):
            ok7(st)
            (st / "pid.19109").write_text("99999\n")
            (st / "args.99999").write_text("socat TCP-LISTEN:19109,reuseaddr,fork TCP:127.0.0.1:9100\n")
        rc2, calls2, killed2, err2 = self._run_script(LXC_SH, one_foreign)
        self.assertEqual(rc2, 1)
        self.assertFalse(killed2, "lxc 脚本对陌生占口绝不 kill")
        self.assertIn("unexpected listener", err2)
        self.assertNotIn("19109:", calls2, "被陌生进程占用的端口不应起新 ssh")


if __name__ == "__main__":
    unittest.main()
