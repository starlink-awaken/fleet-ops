"""probes.d/host_mem.sh 的口径契约。

背景: 2026-12-05 unit-mac-04 崩溃时, 采集面只有 swap_used_pct 越线(97.2%),
距内核 panic 只有 4 分钟, 而 panic 里的关键现场(compressor segments 100%、
90 个 swapfile)完全采不到 ⇒ 补三个只读信号。

平台口径(两个平台的键集合本来就不同, 断言必须按平台写):
  Darwin: panic_count_24h 恒有(数两个 DiagnosticReports 目录里近 24 小时的 .panic
          报告);swap_total_mb/swap_free_mb 仅当 swap 总量>0, 否则整行不输出。
  Linux : panic_count_24h 不产出(只在 Darwin 分支统计 .panic 报告);
          swap_total_mb/swap_free_mb 仅当 /proc/meminfo 的 SwapTotal>0;
          oom_kills_total 来自 /proc/vmstat 的 oom_kill。
⚠ 仓库 CI(.github/workflows/ci.yml)是 ubuntu-latest ⇒ Linux 侧的断言必须真跑,
  不能只在 macOS 上绿;同理 macOS 侧的断言在本机真跑。
"""
import os
import pathlib
import platform
import re
import subprocess
import time
import unittest

PROBE = pathlib.Path(__file__).resolve().parent.parent / "probes.d" / "host_mem.sh"
SYSTEM = platform.system()
DAY_S = 24 * 3600
PROC_MEMINFO = pathlib.Path("/proc/meminfo")
PROC_VMSTAT = pathlib.Path("/proc/vmstat")


def run_probe():
    """跑一次探针 → CompletedProcess(返回值本身不在这里断言, 校验归用例)。"""
    return subprocess.run(["sh", str(PROBE)], capture_output=True, text=True, timeout=20)


def parse_keys(stdout):
    """探针输出 → {key: value}(只认 key=value 行)。"""
    out = {}
    for line in stdout.splitlines():
        if "=" in line:
            k, _, v = line.partition("=")
            out[k.strip()] = v.strip()
    return out


def sysctl_swap_mb():
    """macOS: sysctl -n vm.swapusage → (total_mb, free_mb);读不到 → None。"""
    proc = subprocess.run(["/usr/sbin/sysctl", "-n", "vm.swapusage"],
                          capture_output=True, text=True)
    if proc.returncode != 0:
        return None
    total = re.search(r"total\s*=\s*([0-9.]+)\s*M", proc.stdout)
    free = re.search(r"free\s*=\s*([0-9.]+)\s*M", proc.stdout)
    if not total or not free:
        return None
    return float(total.group(1)), float(free.group(1))


def proc_meminfo_swap_mb():
    """Linux: /proc/meminfo 的 SwapTotal/SwapFree → (total_mb, free_mb);读不到 → None。"""
    try:
        text = PROC_MEMINFO.read_text()
    except OSError:
        return None
    vals = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        if key in ("SwapTotal", "SwapFree"):
            parts = rest.split()
            if parts and parts[0].isdigit():
                vals[key] = int(parts[0])
    if "SwapTotal" not in vals or "SwapFree" not in vals:
        return None
    return vals["SwapTotal"] / 1024, vals["SwapFree"] / 1024


def proc_vmstat_oom_kills():
    """Linux: /proc/vmstat 的 oom_kill 计数;读不到或没有该行 → None。"""
    try:
        text = PROC_VMSTAT.read_text()
    except OSError:
        return None
    m = re.search(r"^oom_kill\s+(\d+)\s*$", text, re.M)
    return int(m.group(1)) if m else None


def panic_report_count():
    """macOS: 用户级 + 系统级 DiagnosticReports 里近 24 小时的 .panic 报告数。

    独立用 Python 数一遍(不复用探针的 shell 逻辑)⇒ 探针数错/漏目录这里就会红。
    """
    dirs = []
    home = os.environ.get("HOME") or ""
    if home:
        dirs.append(pathlib.Path(home) / "Library" / "Logs" / "DiagnosticReports")
    dirs.append(pathlib.Path("/Library/Logs/DiagnosticReports"))
    seen = set()
    now = time.time()
    total = 0
    for d in dirs:
        try:
            key = str(d.resolve())
        except OSError:
            key = str(d)
        if key in seen:      # HOME=/ ⇒ 用户级目录与系统级目录同一条路径 ⇒ 不重复计
            continue
        seen.add(key)
        try:
            entries = list(d.rglob("*.panic"))   # find 是递归的 ⇒ 这里也递归
        except OSError:
            continue
        for p in entries:
            try:
                if now - p.stat().st_mtime < DAY_S:
                    total += 1
            except OSError:
                continue
    return total


class HostMemProbeTests(unittest.TestCase):
    """通用契约(两个平台都跑)。"""

    def setUp(self):
        self.proc = run_probe()
        self.keys = parse_keys(self.proc.stdout)

    def test_probe_exists(self):
        self.assertTrue(PROBE.is_file(), f"缺少探针: {PROBE}")

    def test_probe_never_uses_exit(self):
        """片段按字母序拼进同一段远端 sh, exit 会吞掉后面的片段(见 _template.sh)。"""
        body = PROBE.read_text()
        self.assertNotIn("exit", body.replace("exit_code", ""), "probes.d 片段禁止使用 exit")

    def test_probe_is_posix_sh(self):
        proc = subprocess.run(["sh", "-n", str(PROBE)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_probe_output_keys_are_legal_metric_names(self):
        """输出的键必须是合法指标名(parse_probe 按注册表收键)。"""
        self.assertEqual(self.proc.returncode, 0, self.proc.stderr)
        for key in self.keys:
            self.assertRegex(key, r"^[a-z0-9_]+$", f"非法指标名: {key}")

    def test_probe_writes_nothing_to_stderr(self):
        """诊断噪音不许进采集通道的 stderr(采集器把 stderr 当失败原因)。"""
        self.assertEqual(self.proc.stderr.strip(), "",
                         f"探针往 stderr 写了东西: {self.proc.stderr!r}")

    def test_probe_keys_match_this_platform(self):
        """按平台断言键集合 —— 两个平台的键集合本来就不同。

        Darwin: panic_count_24h 恒有(数 .panic 报告)。
        Linux : panic 计数不产出;oom_kills_total 来自 /proc/vmstat。
        """
        if SYSTEM == "Darwin":
            self.assertIn("panic_count_24h", self.keys)
            self.assertRegex(self.keys["panic_count_24h"], r"^\d+$")
        else:
            self.assertNotIn("panic_count_24h", self.keys,
                             "panic 计数只在 Darwin 分支产出")
            oom = proc_vmstat_oom_kills()
            if oom is None:
                self.assertNotIn("oom_kills_total", self.keys)
            else:
                self.assertIn("oom_kills_total", self.keys)
                self.assertEqual(int(self.keys["oom_kills_total"]), oom)

    def test_swap_metrics_match_platform_source(self):
        """swap 绝对值必须与平台真源一致(容差 1MB);总量为 0 时这两个键必须不出现
        —— 拿不到值就整行不输出, 绝不用 0 冒充正常值。"""
        src = sysctl_swap_mb() if SYSTEM == "Darwin" else proc_meminfo_swap_mb()
        self.assertIsNotNone(src, "读不到本平台的 swap 源数据")
        total_mb, free_mb = src
        if total_mb > 0:
            self.assertIn("swap_total_mb", self.keys)
            self.assertIn("swap_free_mb", self.keys)
            self.assertAlmostEqual(float(self.keys["swap_total_mb"]), total_mb, delta=1)
            self.assertAlmostEqual(float(self.keys["swap_free_mb"]), free_mb, delta=1)
        else:
            self.assertNotIn("swap_total_mb", self.keys)
            self.assertNotIn("swap_free_mb", self.keys)

    def test_panic_count_matches_diagnostic_reports(self):
        """Darwin: panic_count_24h 必须与两个 DiagnosticReports 目录里近 24 小时的
        .panic 报告数一致(独立用 Python 数一遍 ⇒ 探针数错、漏目录都会红)。"""
        if SYSTEM != "Darwin":
            # Linux 分支不统计 .panic 报告 ⇒ 该键在 Linux 上本就不该出现
            self.assertNotIn("panic_count_24h", self.keys)
            return
        expected = panic_report_count()
        self.assertIn("panic_count_24h", self.keys)
        # 容差 1: find 的取整边界 + 两次采样之间可能有新报告落盘
        self.assertAlmostEqual(int(self.keys["panic_count_24h"]), expected, delta=1)


if __name__ == "__main__":
    unittest.main()
