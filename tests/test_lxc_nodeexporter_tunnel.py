"""LXC/VPS 回环 node_exporter 隧道守护脚本测试（hermetic）。"""
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

SCRIPT = Path(__file__).resolve().parent.parent / "tools" / "lxc_nodeexporter_tunnel_keepalive.sh"


class LxcNodeExporterTunnelTests(unittest.TestCase):
    def test_sh_syntax_and_exec_bit(self):
        self.assertTrue(SCRIPT.is_file())
        self.assertTrue(SCRIPT.stat().st_mode & 0o111)
        r = subprocess.run(["/bin/sh", "-n", str(SCRIPT)],
                           check=False, capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_all_seven_loopback_targets_and_keys(self):
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertIn('127.0.0.1:${lp}:127.0.0.1:9100', text)
        self.assertNotIn("0.0.0.0", text)
        self.assertIn('ensure_tunnel() {', text)
        self.assertIn('keyf="$3"', text)
        self.assertIn('"$keyf"', text)
        specs = [
            ('19105', '100.124.26.48', 'id_ed25519_um870'),
            ('19106', '100.120.125.119', 'id_ed25519_um870'),
            ('19107', '100.74.71.119', 'id_ed25519'),
            ('19108', '100.102.71.17', 'id_ed25519'),
            ('19109', '100.84.129.26', 'id_ed25519'),
            ('19110', '100.105.22.93', 'id_ed25519'),
            ('19111', '100.72.90.8', 'id_ed25519'),
        ]
        for lp, ip, key in specs:
            expected = f'ensure_tunnel {lp} "root@{ip}" "$HOME/.ssh/{key}"'
            self.assertIn(expected, text)
        # 防端口与实例错配：按精确 spec 检查不含其它多余端口
        self.assertEqual(text.count("ensure_tunnel 19"), 7)
        for needle in (
            "-o ServerAliveInterval=15", "-o ServerAliveCountMax=3",
            "-o ExitOnForwardFailure=yes", "-o GatewayPorts=no", "</dev/null",
            "lsof -nP -tiTCP:",
            "ps -p",
        ):
            self.assertIn(needle, text)


if __name__ == "__main__":
    unittest.main()
