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
import tempfile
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

    ⚠ 必须排除索引文件 `.contents.panic`: DiagnosticReports 目录里它只是
      **索引**(随新报告落盘而更新), 不是一次崩溃。真机实测(unit-mac-04,
      2026-12-05): 24 小时内真崩溃 3 次, 把它算进去就报 4 ⇒ 恒定虚高 1。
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
            if p.name == ".contents.panic":     # 索引文件, 不是崩溃报告
                continue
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
        # 容差 1 只留给"两次采样之间恰好落了新报告"这一个竞态; 口径错误(多算/少算
        # 一个目录)由 test_panic_count_ignores_diagnostic_reports_index 的精确断言兜住。
        self.assertAlmostEqual(int(self.keys["panic_count_24h"]), expected, delta=1)

    def test_panic_count_ignores_diagnostic_reports_index(self):
        """`.contents.panic` 是 DiagnosticReports 的**索引文件**, 不是崩溃报告 —— 不许计入。

        2026-12-05 真机实测(unit-mac-04): 24 小时内真崩溃 3 次, 探针报 4 ——
        多出来的那个就是 `.contents.panic`。计数虚高 1 不是小数点问题:
        阈值组 `[panic_count_24h]` 是 warn=0.5 / crit=2 ⇒ 真崩 1 次(应 warn)
        会被抬成 2 ⇒ 判 crit("反复崩溃")。

        做法(hermetic, 不依赖本机真实崩溃数): 换 HOME 指向临时目录, 放一份
        真报告 + 一份索引; 系统级目录 `/Library/Logs/DiagnosticReports` 两边都算,
        所以用**差值**断言 ⇒ 与本机状态无关。
        """
        if SYSTEM != "Darwin":
            self.skipTest("panic 计数只在 Darwin 分支产出")
        self.assertIn("panic_count_24h", self.keys)
        base = int(self.keys["panic_count_24h"])
        with tempfile.TemporaryDirectory() as tmp:
            d = pathlib.Path(tmp) / "Library" / "Logs" / "DiagnosticReports"
            d.mkdir(parents=True)
            (d / ".contents.panic").write_text("index")
            (d / "panic-full-2026-12-05-000000.0001.panic").write_text("report")
            env = dict(os.environ, HOME=tmp)
            proc = subprocess.run(["sh", str(PROBE)], capture_output=True, text=True,
                                  timeout=20, env=env)
            got = parse_keys(proc.stdout).get("panic_count_24h")
            self.assertIsNotNone(got,
                                 f"换 HOME 后探针没产出 panic_count_24h: {proc.stdout!r} {proc.stderr!r}")
            # 临时 HOME 只多贡献 1 份【真报告】; 那份额外的索引必须被忽略。
            self.assertEqual(int(got), base + 1,
                             f"索引文件 .contents.panic 被当成了崩溃报告: "
                             f"换 HOME 后={got}, 原 HOME={base}(应只 +1 份真报告)")


# ── 封顶(2026-12-05 最终评审 C-1): find 卡住不能拖死整段远端脚本 ─────────
#
# 背景: 探针片段按字母序拼进**同一段**远端 sh(整段只有 40s 共享预算)。诊断报告目录
# 可能在坏盘上卡死(find 读不动)—— 一个卡死的片段会让整段脚本永远不返回, 采集器只好
# 把**整台机器**判成 down ⇒ 一台**活着**的机器被报成宕机。
#
# ⚠ 用 PATH 影子把 uname 也换成 Darwin: 否则在 Linux CI 上探针根本不会进 Darwin 分支,
#   这条用例会变成"什么都没测"的假绿。

# 影子 find: 用户级目录上挂死(模拟坏盘), 系统级目录立刻返回。
_HANGING_FIND = """#!/bin/sh
case "$1" in
  /Library/Logs/DiagnosticReports) exit 0 ;;
  */Library/Logs/DiagnosticReports) exec sleep 600 2>/dev/null ;;
esac
exit 0
"""
# 影子 uname: 强制走 Darwin 分支(两个平台都能真正跑到 find 那一段)。
_FAKE_UNAME_DARWIN = "#!/bin/sh\nprintf 'Darwin\\n'\n"

_BOUNDED_S = 25.0


def run_probe_with_hanging_find():
    """PATH 影子造假 find(挂死) + 造假 uname(Darwin) → (proc|None, 耗时秒)。

    ⚠ 影子 find 用 exec: 否则 sleep 会变成孤儿进程继续持有测试的输出管道, 测试自己挂住。
    """
    with tempfile.TemporaryDirectory() as tmp:
        home = pathlib.Path(tmp) / "home"
        (home / "Library" / "Logs" / "DiagnosticReports").mkdir(parents=True)
        bin_dir = pathlib.Path(tmp) / "fakebin"
        bin_dir.mkdir(exist_ok=True)
        find = bin_dir / "find"
        find.write_text(_HANGING_FIND)
        find.chmod(0o755)
        uname = bin_dir / "uname"
        uname.write_text(_FAKE_UNAME_DARWIN)
        uname.chmod(0o755)
        env = dict(os.environ)
        env["HOME"] = str(home)
        env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
        started = time.monotonic()
        try:
            proc = subprocess.run(["sh", str(PROBE)], capture_output=True, text=True,
                                  env=env, timeout=_BOUNDED_S)
        except subprocess.TimeoutExpired:
            return None, time.monotonic() - started
        return proc, time.monotonic() - started


class HostMemHangingFindTests(unittest.TestCase):
    """find 挂死 ⇒ 探针有界返回 + panic_count_24h 整行不输出。"""

    @classmethod
    def setUpClass(cls):
        cls.proc, cls.elapsed = run_probe_with_hanging_find()

    def test_probe_returns_within_bounded_time(self):
        self.assertIsNotNone(self.proc,
                             f"find 挂住时探针没有在 {_BOUNDED_S}s 内返回 —— 封顶失效")
        self.assertLess(self.elapsed, _BOUNDED_S,
                        f"探针耗时 {self.elapsed:.1f}s, 超过有界上限")

    def test_probe_exit_code_is_zero(self):
        """探针是片段, 不能用退出语句 —— 挂死路径也必须正常收尾。"""
        self.assertIsNotNone(self.proc)
        self.assertEqual(self.proc.returncode, 0, self.proc.stderr)

    def test_panic_count_not_emitted_when_find_hangs(self):
        """读不到 ⇒ 整行不输出, 绝不用 0 冒充"确实没崩过"。"""
        self.assertIsNotNone(self.proc)
        self.assertNotIn("panic_count_24h", self.proc.stdout,
                         f"find 挂住时 panic_count_24h 必须整行不输出: {self.proc.stdout!r}")

    def test_probe_writes_nothing_to_stderr(self):
        """封顶不能靠往 stderr 写噪音实现(sh 的作业通知会混进采集通道)。"""
        self.assertIsNotNone(self.proc)
        self.assertEqual(self.proc.stderr.strip(), "",
                         f"探针往 stderr 写了东西: {self.proc.stderr!r}")


class PanicSignatureProbeTests(unittest.TestCase):
    """⚠ 2026-12-11(台账 §0.92): panic 现场的两个百分比必须能被现场读数复现。

    2026-12-05 unit-mac-04 内核 panic 日志原文:
      "Compressor Info: 21% of compressed pages limit (OK) and 100% of segments limit (BAD)"
    ⇒⇒ 这两个百分比 = vm.compressor.pages_compressed / pages_compressed_limit 与
      vm.compressor.segment.total / segment.limit ⇒⇒ 探针要把它们**采上来**,
      swap 残留判据才能锚在崩溃现场而不是拍脑袋的字节数上。

    平台口径: 只有 macOS 有 compressor ⇒ panic_sig 标记与两个百分比都只在 Darwin 产出;
    Linux 上这两个指标**不存在**(不适用 ≠ 失败 ⇒ 不许输出 0 冒充)。
    """

    def setUp(self):
        self.proc = run_probe()
        self.keys = parse_keys(self.proc.stdout)

    @staticmethod
    def sysctl_int(name):
        proc = subprocess.run(["/usr/sbin/sysctl", "-n", name], capture_output=True, text=True)
        if proc.returncode != 0:
            return None
        try:
            return int(proc.stdout.strip())
        except ValueError:
            return None

    @unittest.skipUnless(SYSTEM == "Darwin", "compressor 只有 macOS 有")
    def test_panic_sig_marker_is_present(self):
        """平台适用性标记必须恒有 —— 判定侧靠它区分「不适用」与「读不到」。"""
        self.assertEqual(self.keys.get("panic_sig"), "darwin")

    @unittest.skipUnless(SYSTEM == "Darwin", "compressor 只有 macOS 有")
    def test_percentages_match_the_sysctl_source(self):
        """采上来的百分比必须与现场 sysctl 读数一致(不许自己造一个数)。"""
        for metric, num, lim in (("compressor_seg_pct", "vm.compressor.segment.total",
                                  "vm.compressor.segment.limit"),
                                 ("compressor_pages_pct", "vm.compressor.pages_compressed",
                                  "vm.compressor.pages_compressed_limit")):
            n = self.sysctl_int(num)
            l = self.sysctl_int(lim)
            if n is None or not l:
                self.assertNotIn(metric, self.keys, f"{num} 读不到 ⇒⇒ {metric} 必须整行不输出")
                continue
            self.assertIn(metric, self.keys)
            got = float(self.keys[metric])
            self.assertAlmostEqual(got, 100.0 * n / l, places=1,
                                   msg=f"{metric} 与现场 sysctl 读数不符")

    @unittest.skipUnless(SYSTEM == "Darwin", "compressor 只有 macOS 有")
    def test_percentages_are_in_range(self):
        """百分比必须是 0..100 的实数(不是空、不是 NaN)。"""
        for metric in ("compressor_seg_pct", "compressor_pages_pct"):
            if metric not in self.keys:
                continue
            val = float(self.keys[metric])
            self.assertGreaterEqual(val, 0.0)
            self.assertLessEqual(val, 100.0)

    @unittest.skipIf(SYSTEM == "Darwin", "Linux 没有 compressor")
    def test_linux_has_no_panic_signature(self):
        """Linux 上这两个指标**不存在** ⇒⇒ 不许输出 0 冒充(不适用 ≠ 失败)。"""
        self.assertNotIn("panic_sig", self.keys)
        self.assertNotIn("compressor_seg_pct", self.keys)
        self.assertNotIn("compressor_pages_pct", self.keys)


if __name__ == "__main__":
    unittest.main()
