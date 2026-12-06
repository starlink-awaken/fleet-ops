"""probes.d/sec_status.sh 的口径契约(重点: fail2ban 套接字调用必须封顶)。

背景: 探针片段按字母序拼进**同一段**远端 sh(整段只有 40s 共享预算,
tools/collect.py 的 timeout=40)。`fail2ban-client ping` 是**套接字调用** ——
fail2ban 服务端卡住时客户端会无限等 ⇒ 一个卡死的片段会让整段脚本永远不返回,
采集器只好把**整台机器**判成 down(活着的机器被报成宕机)。

⇒ 封顶后必须满足三件事:
  1. 挂死的 fail2ban-client 不能把探针拖住(有界返回);
  2. 超时 ⇒ **不输出** f2b= 那一行(拿不到就别冒充 up/down);
  3. 命令真的失败(rc≠0 且非 143)⇒ f2b=down(别把"服务端挂了"也藏起来)。

⚠ 本文件用 PATH 影子把 uname 换成 Linux: 否则在 macOS 上根本进不到 Linux 分支,
  这几条用例会变成"什么都没测"的假绿。影子 fail2ban-client 用 exec: 否则 sleep 会
  变成孤儿进程继续持有测试的输出管道, 测试自己挂住(同 tests/test_probes_host_mem.py)。

⚠ 三种 shell 都要跑: 采集器推的是远端的 `sh`(tools/collect.py 传的就是 `sh -s`),
  远端可能是 dash(Linux 常见)、bash 3.2(macOS /bin/sh)或 bash 5.x ——
  "超时 ⇒ wait 返回 143" 这条在三种 shell 上都实测成立, 这里把它钉住。
"""
import os
import pathlib
import shutil
import subprocess
import tempfile
import time
import unittest

PROBE = pathlib.Path(__file__).resolve().parent.parent / "probes.d" / "sec_status.sh"

# 影子 uname: 强制走 Linux 分支(两个平台都能真正跑到 fail2ban 那几行)。
_FAKE_UNAME_LINUX = "#!/bin/sh\nprintf 'Linux\\n'\n"
# 影子 fail2ban-client: 三种形态
_FAIL2BAN_OK = "#!/bin/sh\nprintf 'Server replied: pong\\n'\nexit 0\n"
_FAIL2BAN_DOWN = "#!/bin/sh\nexit 1\n"
_FAIL2BAN_HANG = "#!/bin/sh\nexec sleep 600\n"      # exec: 不留孤儿持有管道

# 探针里 fail2ban 的封顶是 3s; 留一倍余量做断言上限(还要留 CI 机器的抖动空间)。
_BOUNDED_S = 25.0

# 远端 `sh` 可能是这几种; 只跑本机确实存在的。
_CANDIDATE_SHELLS = ("/bin/sh", "/bin/dash", "bash")


def available_shells():
    out = []
    for cand in _CANDIDATE_SHELLS:
        path = cand if cand.startswith("/") else shutil.which(cand)
        if path and os.path.exists(path):
            out.append(path)
    return out or ["/bin/sh"]


def run_probe(fakes, shell="/bin/sh", timeout=_BOUNDED_S):
    """PATH 影子造假 uname(→Linux)与若干外部命令 → (proc|None, 耗时秒)。"""
    with tempfile.TemporaryDirectory() as tmp:
        bin_dir = pathlib.Path(tmp) / "fakebin"
        bin_dir.mkdir(exist_ok=True)
        uname = bin_dir / "uname"
        uname.write_text(_FAKE_UNAME_LINUX)
        uname.chmod(0o755)
        for name, body in fakes.items():
            script = bin_dir / name
            script.write_text(body)
            script.chmod(0o755)
        env = dict(os.environ)
        env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
        started = time.monotonic()
        try:
            proc = subprocess.run([shell, str(PROBE)], capture_output=True, text=True,
                                  env=env, timeout=timeout)
        except subprocess.TimeoutExpired:
            return None, time.monotonic() - started
        return proc, time.monotonic() - started


def parse_keys(stdout):
    out = {}
    for line in stdout.splitlines():
        if "=" in line:
            k, _, v = line.partition("=")
            out[k.strip()] = v.strip()
    return out


class SecStatusProbeTests(unittest.TestCase):
    """通用契约。"""

    def test_probe_exists(self):
        self.assertTrue(PROBE.is_file(), f"缺少探针: {PROBE}")

    def test_probe_never_uses_exit(self):
        """片段按字母序拼进同一段远端 sh, exit 会吞掉后面的片段(见 _template.sh)。"""
        body = PROBE.read_text()
        self.assertNotIn("exit", body.replace("exit_code", ""), "probes.d 片段禁止使用 exit")

    def test_probe_is_posix_sh(self):
        proc = subprocess.run(["sh", "-n", str(PROBE)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)


class SecStatusFail2BanTests(unittest.TestCase):
    """fail2ban 套接字调用的三种结局: up / down / 读不到(超时)。"""

    def test_ping_success_reports_up(self):
        for shell in available_shells():
            with self.subTest(shell=shell):
                proc, _ = run_probe({"fail2ban-client": _FAIL2BAN_OK}, shell=shell)
                self.assertIsNotNone(proc)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(parse_keys(proc.stdout).get("f2b"), "up")

    def test_ping_failure_reports_down(self):
        """命令真的失败(rc≠0 且非 143)⇒ f2b=down —— 别把"服务端挂了"也藏起来。"""
        for shell in available_shells():
            with self.subTest(shell=shell):
                proc, _ = run_probe({"fail2ban-client": _FAIL2BAN_DOWN}, shell=shell)
                self.assertIsNotNone(proc)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(parse_keys(proc.stdout).get("f2b"), "down")

    def test_hanging_ping_is_capped_and_emits_nothing(self):
        """挂死的 fail2ban-client ⇒ 探针有界返回, 且 **不输出** f2b= 那一行。

        ⚠ 这是本次封顶的核心断言: 超时 = 读不到 ⇒ 拿不到就别冒充 up/down。
        """
        for shell in available_shells():
            with self.subTest(shell=shell):
                proc, elapsed = run_probe({"fail2ban-client": _FAIL2BAN_HANG}, shell=shell)
                self.assertIsNotNone(
                    proc, f"fail2ban-client 挂住时探针没有在 {_BOUNDED_S}s 内返回"
                          " —— 封顶失效, 整段远端脚本会被拖死")
                self.assertLess(elapsed, _BOUNDED_S, f"探针耗时 {elapsed:.1f}s, 超过有界上限")
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertNotIn("f2b", parse_keys(proc.stdout),
                                 f"超时 ⇒ 读不到 ⇒ 不得输出 f2b=: {proc.stdout!r}")

    def test_hanging_ping_writes_nothing_to_stderr(self):
        """封顶不能靠往 stderr 写噪音实现(采集器把 stderr 当失败原因)。"""
        for shell in available_shells():
            with self.subTest(shell=shell):
                proc, _ = run_probe({"fail2ban-client": _FAIL2BAN_HANG}, shell=shell)
                self.assertIsNotNone(proc)
                self.assertEqual(proc.stderr.strip(), "",
                                 f"探针往 stderr 写了东西: {proc.stderr!r}")

    def test_missing_fail2ban_client_emits_nothing(self):
        """机器上没装 fail2ban ⇒ 整行不输出(不冒充 up/down)。"""
        for shell in available_shells():
            with self.subTest(shell=shell):
                proc, _ = run_probe({}, shell=shell)
                self.assertIsNotNone(proc)
                self.assertNotIn("f2b", parse_keys(proc.stdout),
                                 f"没装 fail2ban-client 时不得输出 f2b=: {proc.stdout!r}")


if __name__ == "__main__":
    unittest.main()
