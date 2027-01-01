"""obs-01 回环到 MBP 主 Prometheus 反向隧道守护脚本测试（hermetic）。"""
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

SCRIPT = Path(__file__).resolve().parent.parent / "tools" / "obs_lxc_prom_forward.sh"


class ObsLxcPromForwardTests(unittest.TestCase):
    def test_posix_syntax_and_exec_bit(self):
        self.assertTrue(SCRIPT.is_file())
        self.assertTrue(SCRIPT.stat().st_mode & 0o111)
        r = subprocess.run(
            ["/bin/sh", "-n", str(SCRIPT)],
            check=False, capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL,
        )
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_reverse_forward_loopback_and_keepalive(self):
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("-R 127.0.0.1:19091:127.0.0.1:9091", text)
        self.assertIn("root@100.108.26.53", text)
        self.assertIn("-o ExitOnForwardFailure=yes", text)
        self.assertIn("-o ServerAliveInterval=15", text)
        self.assertIn("-o ServerAliveCountMax=3", text)
        self.assertIn("-o GatewayPorts=no", text)
        self.assertIn("</dev/null", text)
        # 端到端检查远端回环监听，避免本地 ssh 假活；幂等退出 0
        self.assertIn("nc -z -w 2 127.0.0.1 19091", text)


if __name__ == "__main__":
    unittest.main()
