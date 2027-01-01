"""mac-04 真 node_exporter 回环部署与 MBP SSH 隧道守护脚本测试（hermetic）。"""
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOOPBACK_SH = ROOT / "tools" / "mac04_node_exporter_loopback.sh"
TUNNEL_SH = ROOT / "tools" / "mac04_nodeexporter_tunnel_keepalive.sh"


class Mac04NodeExporterTunnelTests(unittest.TestCase):
    def test_scripts_posix_syntax_valid_and_executable(self):
        for p in (LOOPBACK_SH, TUNNEL_SH):
            self.assertTrue(p.is_file(), str(p))
            self.assertTrue(p.stat().st_mode & 0o111, f"{p.name} 需带执行位")
            r = subprocess.run(
                ["/bin/sh", "-n", str(p)],
                check=False, capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL,
            )
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_loopback_exporter_binds_only_loopback_19100(self):
        text = LOOPBACK_SH.read_text(encoding="utf-8")
        self.assertIn("--web.listen-address=127.0.0.1:19100", text)
        self.assertNotIn("--web.listen-address=0.0.0.0", text)
        self.assertNotIn("--web.listen-address=:9100", text)
        self.assertIn("lsof -nP -iTCP:19100", text)
        self.assertIn("</dev/null", text)

    def test_tunnel_keepalive_forward_and_keepalive_opts(self):
        text = TUNNEL_SH.read_text(encoding="utf-8")
        self.assertIn("-L 127.0.0.1:19104:127.0.0.1:19100", text)
        self.assertIn("xiamingxing@100.106.3.109", text)
        self.assertIn("-o ExitOnForwardFailure=yes", text)
        self.assertIn("-o ServerAliveInterval=15", text)
        self.assertIn("-o ServerAliveCountMax=3", text)
        self.assertIn("-o GatewayPorts=no", text)
        self.assertIn("</dev/null", text)
        # 幂等守护：已监听直接退出，避免重复拉起抢占端口
        self.assertIn("lsof -nP -tiTCP:19104 -sTCP:LISTEN", text)
        self.assertIn('ps -p "$LPID" -o args=', text)
        self.assertIn("exit 0", text)


if __name__ == "__main__":
    unittest.main()
