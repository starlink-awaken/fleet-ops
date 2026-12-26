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

⚠⚠⚥ 2026-12-09 加固: 断言加了**一次重试**(见 run_probe_until 的注释)⇒ ⇒ 因为封顶
  机制「后台 sleep 3 + kill」的触发时刻取决于宿主调度 ⇒ ⇒ 极端负载下会把**环境抖动**
  误判成契约破坏(基线提交上实测 6 次里红 1 次)⇒ ⇒ 重试只用于区分「抖动」与「确定性破坏」,
  **确定性破坏两次都会复现 ⇒ ⇒ 照红** ⇒ ⇒ 并由 test_retry_discipline_* 两条用例把这条
  纪律本身钉住(重试不能把红灯关掉)。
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
        merged_fakes = {
            "pgrep": "#!/bin/sh\nexit 1\n",
            "systemctl": "#!/bin/sh\nexit 1\n",
            **fakes,
        }
        for name, body in merged_fakes.items():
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


# ⚠⚠⚥ 封顶机制是「后台 ( sleep 3; kill -TERM ) + wait」(probes.d/sec_status.sh)⇒ ⇒
#   它的**触发时刻取决于宿主调度**, 于是有两种**环境抖动**会把测试点红, 而两者都不是
#   探针契约被破坏:
#   (a) 封顶迟到 ⇒ ⇒ 探针超过断言上限 ⇒ ⇒ 被误判成「封顶失效」;
#   (b) 封顶把一个「本来会秒退」的子进程先杀掉(子进程还没跑到自己的 exit)⇒ ⇒
#       wait 返回 143 ⇒ ⇒ 拿不到 f2b 判定 ⇒ ⇒ 被误判成「该报的没报」。
#   实测(2026-12-09): 基线提交 5e0a57a 上连跑 6 次就有 1 次红; 单独跑该文件、8 路并发、
#   8 个忙循环压满 CPU 都复现不出来 ⇒ ⇒ 只在**全量套件**的进程压力下偶发。
# ⇒ ⇒ 判据: **确定性的破坏在两次尝试里都会复现** ⇒ ⇒ 只在**第一次**出异常时重试一次,
#   第二次仍异常才判失败 ⇒ ⇒ 契约没被放宽(真的坏 ⇒ 两次都坏 ⇒ 照红), 但单次调度抖动
#   不再把 CI/本地全量点红 ⇒ ⇒ 这是「把环境抖动与契约破坏分开」, 不是「把红灯关掉」。
def _verdict_ok(proc, expect):
    """proc 是否给出了期望判定; proc 为 None(超时)算异常。"""
    if proc is None:
        return False
    return expect(parse_keys(proc.stdout))


def run_probe_until(fakes, shell="/bin/sh", expect=lambda keys: True,
                    timeout=_BOUNDED_S):
    """跑探针直到拿到期望判定; 最多两次 ⇒ ⇒ 返回 (proc, 耗时秒, 第几次拿到)。

    第一次异常 ⇒ ⇒ 判为环境抖动 ⇒ ⇒ 重试一次; 第二次仍异常 ⇒ ⇒ 原样返回(由断言判红)。
    """
    proc, elapsed = run_probe(fakes, shell=shell, timeout=timeout)
    if _verdict_ok(proc, expect):
        return proc, elapsed, 1
    proc2, elapsed2 = run_probe(fakes, shell=shell, timeout=timeout)
    if _verdict_ok(proc2, expect):
        return proc2, elapsed2, 2
    return proc2, elapsed2, 2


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
                proc, _, _ = run_probe_until({"fail2ban-client": _FAIL2BAN_OK}, shell=shell,
                                             expect=lambda k: k.get("f2b") == "up")
                self.assertIsNotNone(proc)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(parse_keys(proc.stdout).get("f2b"), "up")

    def test_ping_failure_reports_down(self):
        """命令真的失败(rc≠0 且非 143)⇒ f2b=down —— 别把"服务端挂了"也藏起来。"""
        for shell in available_shells():
            with self.subTest(shell=shell):
                proc, _, _ = run_probe_until({"fail2ban-client": _FAIL2BAN_DOWN}, shell=shell,
                                             expect=lambda k: k.get("f2b") == "down")
                self.assertIsNotNone(proc)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(parse_keys(proc.stdout).get("f2b"), "down")

    def test_permission_denied_client_with_active_systemd_reports_up(self):
        """非 root 因套接字 0700 权限被拒(rc=255)但 systemd 判 active ⇒ f2b=up，不误报服务停止。"""
        denied_client = "#!/bin/sh\necho 'Permission denied to socket' >&2\nexit 255\n"
        active_systemctl = "#!/bin/sh\n[ \"$1\" = \"is-active\" ] && [ \"$2\" = \"fail2ban\" ] && { printf 'active\\n'; exit 0; }\nexit 3\n"
        for shell in available_shells():
            with self.subTest(shell=shell):
                proc, _, _ = run_probe_until(
                    {"fail2ban-client": denied_client, "pgrep": "#!/bin/sh\nexit 1\n", "systemctl": active_systemctl},
                    shell=shell,
                    expect=lambda k: k.get("f2b") == "up",
                )
                self.assertIsNotNone(proc)
                self.assertEqual(parse_keys(proc.stdout).get("f2b"), "up")

    def test_permission_denied_client_with_dead_service_reports_down(self):
        """client 被拒但进程与 systemd 都不在 ⇒ 仍是 f2b=down（不放过真实停机）。"""
        denied_client = "#!/bin/sh\nexit 255\n"
        inactive_systemctl = "#!/bin/sh\nprintf 'inactive\\n'\nexit 3\n"
        for shell in available_shells():
            with self.subTest(shell=shell):
                proc, _, _ = run_probe_until(
                    {"fail2ban-client": denied_client, "pgrep": "#!/bin/sh\nexit 1\n", "systemctl": inactive_systemctl},
                    shell=shell,
                    expect=lambda k: k.get("f2b") == "down",
                )
                self.assertIsNotNone(proc)
                self.assertEqual(parse_keys(proc.stdout).get("f2b"), "down")

    def test_client_failure_with_running_process_reports_up(self):
        """client 失败但 fail2ban-server 进程在（pgrep 命中）⇒ f2b=up。"""
        for shell in available_shells():
            with self.subTest(shell=shell):
                proc, _, _ = run_probe_until(
                    {"fail2ban-client": _FAIL2BAN_DOWN, "pgrep": "#!/bin/sh\nexit 0\n"},
                    shell=shell,
                    expect=lambda k: k.get("f2b") == "up",
                )
                self.assertIsNotNone(proc)
                self.assertEqual(parse_keys(proc.stdout).get("f2b"), "up")

    def test_hanging_ping_is_capped_and_emits_nothing(self):
        """挂死的 fail2ban-client ⇒ 探针有界返回, 且 **不输出** f2b= 那一行。

        ⚠ 这是本次封顶的核心断言: 超时 = 读不到 ⇒ 拿不到就别冒充 up/down。
        """
        for shell in available_shells():
            with self.subTest(shell=shell):
                proc, elapsed, _ = run_probe_until({"fail2ban-client": _FAIL2BAN_HANG},
                                                    shell=shell,
                                                    expect=lambda k: "f2b" not in k)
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
                proc, _, _ = run_probe_until({"fail2ban-client": _FAIL2BAN_HANG}, shell=shell,
                                             expect=lambda k: "f2b" not in k)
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


class RetryDisciplineTests(unittest.TestCase):
    """⚠⚠⚥ 把「一次重试」这条纪律本身钉住 —— 重试不许变成「把红灯关掉」。

    背景: 2026-12-09 发现封顶机制的触发时刻依赖宿主调度 ⇒ ⇒ 单次异常可能是环境抖动
    ⇒ ⇒ 断言加了重试 ⇒ ⇒ **代价是必须证明重试判不出真问题**。
    """

    def test_retry_returns_on_first_attempt_when_expectation_holds(self):
        proc, _, attempt = run_probe_until({"fail2ban-client": _FAIL2BAN_OK},
                                            expect=lambda k: k.get("f2b") == "up")
        self.assertIsNotNone(proc)
        self.assertEqual(attempt, 1, "第一次就满足期望时不该重试")

    def test_retry_gives_up_after_two_deterministic_failures(self):
        """期望永远不满足 ⇒ ⇒ 两次都失败 ⇒ ⇒ 原样返回(由调用方的断言判红)。"""
        proc, _, attempt = run_probe_until({"fail2ban-client": _FAIL2BAN_OK},
                                            expect=lambda k: k.get("f2b") == "down")
        self.assertIsNotNone(proc)
        self.assertEqual(attempt, 2, "确定性破坏必须试满两次")
        self.assertEqual(parse_keys(proc.stdout).get("f2b"), "up",
                         "重试后必须返回真实判定(这里是 up), 而不是把失败吞掉")

    def test_retry_does_not_rescue_a_timeout(self):
        """探针真的挂死(超过上限)⇒ ⇒ 两次都挂 ⇒ ⇒ 仍然返回 None ⇒ ⇒ 断言照红。"""
        proc, _, attempt = run_probe_until({"fail2ban-client": _FAIL2BAN_HANG},
                                            expect=lambda k: "f2b" not in k, timeout=0.5)
        self.assertIsNone(proc, "挂死的探针必须返回 None(让断言判红)")
        self.assertEqual(attempt, 2)


if __name__ == "__main__":
    unittest.main()
