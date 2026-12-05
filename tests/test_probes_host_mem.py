"""probes.d/host_mem.sh 的口径契约。

背景: 2026-12-05 unit-mac-04 崩溃时, 采集面只有 swap_used_pct 越线(97.2%),
距内核 panic 只有 4 分钟, 而 panic 里的关键现场(compressor segments 100%、
90 个 swapfile)完全采不到 ⇒ 补三个只读信号。
"""
import pathlib
import subprocess
import unittest

PROBE = pathlib.Path(__file__).resolve().parent.parent / "probes.d" / "host_mem.sh"


class HostMemProbeTests(unittest.TestCase):
    def test_probe_exists(self):
        self.assertTrue(PROBE.is_file(), f"缺少探针: {PROBE}")

    def test_probe_never_uses_exit(self):
        """片段按字母序拼进同一段远端 sh, exit 会吞掉后面的片段(见 _template.sh)。"""
        body = PROBE.read_text()
        self.assertNotIn("exit", body.replace("exit_code", ""), "probes.d 片段禁止使用 exit")

    def test_probe_is_posix_sh(self):
        proc = subprocess.run(["sh", "-n", str(PROBE)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_probe_outputs_expected_keys(self):
        proc = subprocess.run(["sh", str(PROBE)], capture_output=True, text=True, timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        keys = {line.split("=", 1)[0] for line in proc.stdout.splitlines() if "=" in line}
        # macOS 上 swap 可能为 0 ⇒ 没有 swap 就不输出 swap_*;panic 计数必须始终有值
        self.assertIn("panic_count_24h", keys)
        for key in keys:
            self.assertRegex(key, r"^[a-z0-9_]+$", f"非法指标名: {key}")
