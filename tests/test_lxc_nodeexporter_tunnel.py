"""LXC 回环 node_exporter 双隧道守护脚本测试（hermetic）。"""
import subprocess
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "tools" / "lxc_nodeexporter_tunnel_keepalive.sh"


class LxcNodeExporterTunnelTests(unittest.TestCase):
    def test_sh_syntax_and_exec_bit(self):
        self.assertTrue(SCRIPT.is_file())
        self.assertTrue(SCRIPT.stat().st_mode & 0o111)
        r = subprocess.run(["/bin/sh", "-n", str(SCRIPT)],
                           check=False, capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_loopback_only_targets_and_keepalive(self):
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertIn('127.0.0.1:${lp}:127.0.0.1:9100', text)
        self.assertNotIn("0.0.0.0", text)
        for needle in (
            'ensure_tunnel 19105 "root@100.124.26.48"',
            'ensure_tunnel 19106 "root@100.120.125.119"',
            "-i "  # 显式密钥路径
        ):
            self.assertIn(needle if needle != "-i " else 'i "$HOME/.ssh/id_ed25519_um870"', text)
        self.assertIn("-o ServerAliveInterval=15", text)
        self.assertIn("-o ServerAliveCountMax=3", text)
        self.assertIn("-o ExitOnForwardFailure=yes", text)
        self.assertIn("-o GatewayPorts=no", text)
        self.assertIn("</dev/null", text)
        self.assertIn("lsof -nP -iTCP:", text)


if __name__ == "__main__":
    unittest.main()
