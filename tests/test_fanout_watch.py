"""tests/test_fanout_watch.py —— fanout-watch v9(谁在调用 :4000 的只读归案监视器)行为契约。

覆盖 B1/B2 的硬要求:
  1. 链解算的**功能性**测试:构造假的 ps 快照(含 curl ← sshd-session@notty ←
     sshd-session [postauth] 三层链),断言解算出**三层**且层级顺序正确;
     并覆盖「快照缺层 → 实时 ps 兜底 → 仍缺 → <missing pid=N>」这条路径。
  2. **行为性**断言:FW_MAX_SECONDS=1 时脚本**自己退出**,退出码 0,且未超时。
  3. **有界性**断言:FW_LOG_MAX_MB 很小时日志被轮转(出现带序号的上一份)。
  4. **只读性**断言:脚本全文不含 state.json / history.jsonl / alerts.json 的写引用。
  5. **静态**断言:shellcheck 干净(环境无 shellcheck 则跳过并说明)。
  6. **端到端**检测:假 netstat + 假 ps 注入 PATH ⇒ CLIENT 行带**对端 IP** 与 state、
     ≥3 层祖先链、逐命名的进程表快照文件、(cport,pid) 去重只落一次、4000|8000 双端口都抓。

另有一组**回归护栏**(结构性,针对 B1.2 的 fork 削减要求):热循环内不得出现
逐行 grep / `echo | while` 管道 / 每轮命令替换。这些不是同义反复的功能断言,
而是防止有人把 v8 的高 CPU 写法改回来的守门条。

运行:uv run --python 3.12 python -m unittest discover -s tests
"""
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import time
import unittest

REPO = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = REPO / "hosts" / "unit-mac-04" / "omlx" / "bin" / "fanout-watch"

# 假 ps 快照:一条 curl ← sshd-session@notty ← sshd-session [postauth]
FAKE_PS_TABLE = """  PID  PPID ELAPSED COMMAND
62378 62379   00:00:03 /usr/bin/curl -s --noproxy '*' -m 4 -o /dev/null http://unit-mac-04.starling-lungfish.ts.net:4000/v1/models
62379 62380  1-02:03:11 /usr/libexec/sshd-session: xiamingxing@notty
62380     1  1-02:03:11 /usr/libexec/sshd-session: xiamingxing [postauth]
"""

# 假 netstat:两行客户端侧(分别打 :4000 / :8000),列位与 macOS `netstat -anv -p tcp` 一致
FAKE_NETSTAT = """Active Internet connections (including servers)
Proto Recv-Q Send-Q  Local Address          Foreign Address        (state)          rxbytes      txbytes  rhiwat  shiwat          process:pid    state  options           gencnt    flags   flags1 usecnt rtncnt fltrs
tcp4       0      0  192.168.7.21.52345         100.106.3.109.4000      ESTABLISHED     0            0  131072  131072         curl:62378  00100 00000106 000000000003cdc9 00000000 00000800      1      0 000000
tcp4       0      0  192.168.7.21.52346         100.106.3.109.8000      CLOSE_WAIT      0            0  131072  131072     python3.13:62390  00100 00000106 000000000003cdc9 00000000 00000800      1      0 000000
"""

FAKE_PS = """#!/bin/sh
# 假 ps:`-axo` 出整表;`-p <pid>` 出单行(格式 pid ppid etime command)
case "$1" in
    -axo)
        cat "$FAKE_PS_FILE"
        ;;
    -p)
        awk -v p="$2" '$1 == p { c = $0; sub(/^[^ ]+ +[^ ]+ +[^ ]+ +/, "", c); print $1, $2, $3, c; exit }' "$FAKE_PS_FILE"
        ;;
esac
exit 0
"""

FAKE_NETSTAT_SH = """#!/bin/sh
cat "$FAKE_NETSTAT_FILE"
exit 0
"""


def _write_exec(path: pathlib.Path, body: str) -> None:
    path.write_text(body)
    path.chmod(0o755)


class FanoutWatchChainTests(unittest.TestCase):
    """链解算的功能性测试:直接打脚本的 FW_CHAIN_FROM 自测入口。"""

    def _chain(self, table: str, pid: str) -> str:
        with tempfile.TemporaryDirectory() as td:
            snap = pathlib.Path(td) / "ps.txt"
            snap.write_text(table)
            proc = subprocess.run(
                ["/bin/sh", str(SCRIPT), pid],
                env={**os.environ, "FW_CHAIN_FROM": str(snap)},
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return proc.stdout

    def test_chain_resolves_three_levels_in_order(self) -> None:
        out = self._chain(FAKE_PS_TABLE, "62378")
        levels = re.findall(r"level(\d+): (.*)", out)
        self.assertEqual(len(levels), 3, f"期望 3 层链,实得:\n{out}")
        self.assertEqual([lv for lv, _ in levels], ["0", "1", "2"])
        # 层级顺序:pid 逐层向上,命令逐层切换
        self.assertIn("62378", levels[0][1])
        self.assertIn("curl", levels[0][1])
        self.assertIn("sshd-session: xiamingxing@notty", levels[1][1])
        self.assertIn("sshd-session: xiamingxing [postauth]", levels[2][1])
        # 祖先 pid 单调向上(level2 的父是 1 ⇒ 链到顶)
        self.assertIn("62379", levels[1][1])
        self.assertIn("62380", levels[2][1])

    def test_chain_from_snapshot_wins_over_live_ps(self) -> None:
        """快照里有 ⇒ 用快照的行(命令来自快照,而不是实时 ps)。"""
        out = self._chain(FAKE_PS_TABLE, "62378")
        self.assertIn("/usr/bin/curl", out)
        self.assertNotIn("<missing", out)

    def test_chain_marks_missing_level_when_neither_source_has_it(self) -> None:
        """快照缺层且实时 ps 也查不到 ⇒ 写 <missing pid=N>,不静默断链。"""
        table = "  PID  PPID ELAPSED COMMAND\n62378 62379   00:00:03 /usr/bin/curl http://x:4000/v1/models\n"
        out = self._chain(table, "62378")
        self.assertIn("level0:", out)
        self.assertIn("level1: <missing pid=62379>", out)
        self.assertNotIn("level2:", out)


class FanoutWatchBehaviourTests(unittest.TestCase):
    """行为性 + 有界性断言:脚本自己退出、日志轮转。"""

    def test_script_self_exits_at_max_seconds(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = {
                **os.environ,
                "FW_OUT": str(pathlib.Path(td) / "fw.log"),
                "FW_SNAPDIR": str(pathlib.Path(td) / "snaps"),
                "FW_MAX_SECONDS": "1",
            }
            t0 = time.time()
            proc = subprocess.run(
                ["/bin/sh", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=30
            )
            elapsed = time.time() - t0
            self.assertEqual(proc.returncode, 0, f"退出码应为 0: {proc.stderr}")
            self.assertLess(elapsed, 20, f"应在 ~1 s 后自己退出,实得 {elapsed:.1f}s")
            self.assertIn("v9 启动", pathlib.Path(env["FW_OUT"]).read_text())

    def test_log_rotates_when_max_mb_is_tiny(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out = pathlib.Path(td) / "fw.log"
            env = {
                **os.environ,
                "FW_OUT": str(out),
                "FW_SNAPDIR": str(pathlib.Path(td) / "snaps"),
                "FW_LOG_MAX_MB": "0.01",
                "FW_MAX_SECONDS": "8",
            }
            proc = subprocess.Popen(
                ["/bin/sh", str(SCRIPT)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )
            try:
                deadline = time.time() + 10
                while time.time() < deadline and not out.exists():
                    time.sleep(0.1)
                self.assertTrue(out.exists(), "脚本没写日志")
                # 灌入超过上限的内容(0.01 MB ≈ 10 KB)
                with out.open("a") as fh:
                    fh.write("X" * 30000 + "\n")
                rotated = pathlib.Path(str(out) + ".1")
                deadline = time.time() + 12
                while time.time() < deadline and not rotated.exists():
                    time.sleep(0.2)
                self.assertTrue(rotated.exists(), "日志超限未轮转出带序号的上一份")
                self.assertGreater(rotated.stat().st_size, 0)
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:  # pragma: no cover
                    proc.kill()


class FanoutWatchEndToEndTests(unittest.TestCase):
    """端到端:假 netstat + 假 ps 注入 PATH,验证检测核心与归案链。"""

    def _run(self, td: str) -> str:
        bindir = pathlib.Path(td) / "bin"
        bindir.mkdir()
        psfile = pathlib.Path(td) / "ps.txt"
        psfile.write_text(FAKE_PS_TABLE)
        nsfile = pathlib.Path(td) / "netstat.txt"
        nsfile.write_text(FAKE_NETSTAT)
        _write_exec(bindir / "ps", FAKE_PS)
        _write_exec(bindir / "netstat", FAKE_NETSTAT_SH)
        out = pathlib.Path(td) / "fw.log"
        env = {
            **os.environ,
            "PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}",
            "FAKE_PS_FILE": str(psfile),
            "FAKE_NETSTAT_FILE": str(nsfile),
            "FW_OUT": str(out),
            "FW_SNAPDIR": str(pathlib.Path(td) / "snaps"),
            "FW_MAX_SECONDS": "3",
            "FW_SLEEP": "0",
        }
        proc = subprocess.run(
            ["/bin/sh", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return out.read_text()

    def test_client_line_carries_peer_ip_and_state(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            text = self._run(td)
        self.assertRegex(
            text,
            r"CLIENT .*cport=52345 .*pid=62378 .*target=100\.106\.3\.109:4000 .*state=ESTABLISHED",
        )
        # 端口集合 4000|8000 都要抓;8000 那行是 CLOSE_WAIT(全状态匹配)
        self.assertRegex(
            text,
            r"CLIENT .*cport=52346 .*pid=62390 .*target=100\.106\.3\.109:8000 .*state=CLOSE_WAIT",
        )

    def test_ancestor_chain_has_three_levels(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            text = self._run(td)
        idx = [text.find(f"level{i}:") for i in range(3)]
        self.assertTrue(all(i >= 0 for i in idx), f"缺层级:\n{text}")
        self.assertEqual(idx, sorted(idx), f"层级顺序不对:\n{text}")
        self.assertIn("sshd-session: xiamingxing@notty", text)
        self.assertIn("sshd-session: xiamingxing [postauth]", text)

    def test_hit_writes_process_table_snapshot_named_by_pid(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            text = self._run(td)
            snaps = sorted((pathlib.Path(td) / "snaps").glob("ps-*-62378.txt"))
            self.assertEqual(len(snaps), 1, f"应有以 pid 命名的快照文件,实得 {snaps}")
            body = snaps[0].read_text()
            self.assertIn("sshd-session: xiamingxing@notty", body)
            self.assertIn(str(snaps[0]), text)

    def test_dedupe_by_cport_pid_emits_once(self) -> None:
        """同一 (cport,pid) 在 180 s 内只落一次。"""
        with tempfile.TemporaryDirectory() as td:
            text = self._run(td)
        self.assertEqual(text.count("pid=62378 proc=curl"), 1, text)
        self.assertEqual(text.count("pid=62390 proc=python3.13"), 1, text)


class FanoutWatchStaticTests(unittest.TestCase):
    """静态断言:只读性 + shellcheck + 热循环 fork 削减的回归护栏。"""

    def test_script_does_not_touch_service_state_files(self) -> None:
        body = SCRIPT.read_text()
        for name in ("state.json", "history.jsonl", "alerts.json"):
            self.assertNotIn(name, body, f"脚本不得引用 {name}")

    def test_script_is_executable(self) -> None:
        self.assertTrue(os.access(SCRIPT, os.X_OK), f"{SCRIPT} 需可执行")

    def test_shellcheck_clean(self) -> None:
        if not shutil.which("shellcheck"):
            self.skipTest("环境无 shellcheck,跳过该条(见交付报告 B4-5)")
        proc = subprocess.run(
            ["shellcheck", str(SCRIPT)], capture_output=True, text=True, timeout=120
        )
        self.assertEqual(proc.stdout, "", f"shellcheck 有输出:\n{proc.stdout}")
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def _hot_loop_region(self) -> str:
        body = SCRIPT.read_text()
        start = body.index("# ==== 热循环开始")
        end = body.index("# ==== 热循环结束")
        return body[start:end]

    def test_hot_loop_has_no_row_wise_grep_or_pipe_to_while(self) -> None:
        hot = self._hot_loop_region()
        self.assertNotIn("grep -q", hot, "热循环不得逐行 grep 去重")
        self.assertNotIn("| while", hot, "热循环不得用管道喂 while(每轮多 2 次 fork)")
        self.assertNotIn("| grep", hot, "热循环不得逐行 grep")
        self.assertNotIn("| sed", hot, "热循环不得逐行 sed")

    def test_hot_loop_has_no_per_iteration_command_substitution(self) -> None:
        """热循环内不得有命令替换(命中时取时间戳已挪进 record_hit)。"""
        hot = self._hot_loop_region()
        self.assertEqual(hot.count("$("), 0, f"热循环内不得有命令替换:\n{hot}")
        self.assertNotIn("date", hot, "热循环内不得调 date(时间戳只在命中时取一次)")


if __name__ == "__main__":
    unittest.main()
