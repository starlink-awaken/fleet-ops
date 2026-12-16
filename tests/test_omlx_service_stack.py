"""oMLX 服务栈常驻化(系统域 LaunchDaemon)的口径契约。

背景(2026-12-06 真机实测, 不是推演):
  ① 三个系统域作业**全部** spawn 失败 —— "last exit code = 78: EX_CONFIG"、
     "job state = spawn failed", 而 /var/log/omlx/ 里**一个日志文件都没生成**。
     根因: launchd 在**降权到 UserName 之后**才打开 StandardOutPath/StandardErrorPath;
     /var/log/omlx 若是 root:wheel 0755, 登录用户在 other 位只有 r-x ⇒ open() EACCES
     ⇒ EX_CONFIG。 ⇒ 部署脚本必须把日志目录的属主设成作业的 UserName。
  ② `omlx health` **恒返回 0** —— 探活命令说谎。run-resident.sh 的保活分支因此
     永远判成"健康" ⇒ 常驻模型从来没被拉起来; 回收分支也永远判成"健康"
     ⇒ 每 60 秒对所有槽位重复喊一遍"卸载"。 ⇒ cmd_health 必须用退出码说话。
  ③ 常驻守护自己也会 `omlx serve` 拉起模型 —— 它和 :9000 代理一样是**加载路径**,
     必须用同一把内存预算尺子, 否则守卫只防住了一半。

本测试锁住以上三条, 以及部署脚本"装完当场验"的不变量 —— 2026-12-06 那次
"三个作业都 LOADED 但全灭"正是"只验已加载、不验在跑"漏掉的。
"""
import contextlib
import http.server
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import plistlib
import socket
import subprocess
import sys
import tempfile
import threading
import unittest

REPO = pathlib.Path(__file__).resolve().parent.parent
OMLX_DIR = REPO / "hosts" / "unit-mac-04" / "omlx"
CLI = OMLX_DIR / "bin" / "omlx"
LOADPLAN = OMLX_DIR / "bin" / "omlx_loadplan.py"
LAUNCHD_DIR = OMLX_DIR / "launchd"
DAEMON_DIR = OMLX_DIR / "launchd-daemon"
MODELS_JSON = OMLX_DIR / "conf" / "models.json"
SYNC = REPO / "scripts" / "sync_omlx_volume.sh"
JOBS = ("autostart", "gateway", "resident")


def _load_module(name: str, path: pathlib.Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class _FakeModelsHandler(http.server.BaseHTTPRequestHandler):
    """最小 OpenAI 兼容 /v1/models 响应(给探活的健康路径用)。"""

    def do_GET(self):
        body = json.dumps({"data": [{"id": "fake-model"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _closed_port() -> int:
    """拿一个确定没人监听的端口(绑定后立刻释放)。"""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _dead_pid() -> int:
    """一个已经结束、可以确定不复用的 pid(用来模拟陈旧的 pid 文件)。"""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


class HealthExitCodeTests(unittest.TestCase):
    """`omlx health` 必须在退出码上说实话。"""

    @classmethod
    def setUpClass(cls):
        cls.cli = _load_module("omlx_cli_under_test", CLI)

    def _args(self, key):
        import argparse
        return argparse.Namespace(key=key)

    def test_health_exits_nonzero_when_port_closed(self):
        """端口没开 ⇒ 必须以非 0 退出。

        原来这里恒返回 0 ⇒ 常驻守护永远判"健康" ⇒ 常驻模型从来没被拉起来,
        而日志里看不出任何异常(探活命令说谎, 守护进程就空转)。
        """
        port = _closed_port()
        conf = {"host": "127.0.0.1", "models": {"m": {"port": port}}}
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                self.cli.cmd_health(conf, self._args("m"))
        self.assertEqual(ctx.exception.code, 1)

    def test_health_exits_zero_when_backend_answers(self):
        """后端真的应答 ⇒ 退出码 0(别把健康也判成失败)。"""
        srv = http.server.HTTPServer(("127.0.0.1", 0), _FakeModelsHandler)
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)

        port = srv.server_address[1]
        conf = {"host": "127.0.0.1", "models": {"m": {"port": port}}}
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(self.cli.cmd_health(conf, self._args("m")))

    def test_health_reports_unhealthy_key_in_full_listing(self):
        """不带 key 的全量形态也要把不健康的槽位点出来(否则没法排查)。"""
        port = _closed_port()
        conf = {"host": "127.0.0.1", "models": {"m": {"port": port}}}
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit):
                self.cli.cmd_health(conf, self._args(None))


class LoadPlanCliTests(unittest.TestCase):
    """预算守卫的 CLI 薄壳 —— 常驻守护与代理共用同一把尺子。"""

    @classmethod
    def setUpClass(cls):
        cls.lp = _load_module("omlx_loadplan_under_test", LOADPLAN)

    def _run(self, key, budget=None, loaded=None, models=None, run_dir=None):
        # 默认预算**从模块派生** —— 别在测试里再写死一份(2026-12-10 订正, 台账 §0.58)
        if budget is None:
            budget = self.lp.DEFAULT_BUDGET_GB
        argv = ["--models", str(models or MODELS_JSON), "--key", key,
                "--budget-gb", str(budget)]
        if loaded is not None:
            argv += ["--loaded", loaded]
        if run_dir is not None:
            argv += ["--run-dir", str(run_dir)]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            with contextlib.redirect_stderr(buf):
                rc = self.lp._load_cli(argv)
        self._last_output = buf.getvalue()
        return rc

    def test_allows_when_it_fits(self):
        self.assertEqual(self._run("coding"), 0)

    def test_refuses_when_over_budget(self):
        """这就是 2026-12-05 那次 panic 要拦的动作(59GB > 40GB)。"""
        self.assertEqual(self._run("coding-fast", budget=40, loaded="coding"), 1)

    def test_refuses_unknown_key(self):
        self.assertEqual(self._run("no-such-model"), 1)

    def test_missing_config_fails_closed(self):
        """配置读不了 ⇒ 拒绝加载(退出码 2), 不放行。"""
        self.assertEqual(self._run("coding", models=pathlib.Path("/nope/models.json")), 2)

    def test_budget_comes_from_the_shared_default(self):
        """CLI 的默认预算必须与纯函数模块的默认值同源, 不能各写一份。

        ⚠ 2026-12-10 重标定(台账 §0.58 / W7-F21): 72 → 42
          ⇒⇒ 由「机侧上限 80 GB - 8 GB 余量」除以实测占用比 1.70 换算而来
          ⇒⇒ 两个工具(加载预算 / 机侧上限)从此**同一把尺子**(总占用口径)。
        """
        self.assertEqual(self.lp.DEFAULT_BUDGET_GB, 42.0)
        self.assertEqual(
            self.lp.DEFAULT_BUDGET_GB,
            round((self.lp.MACHINE_CEILING_GB - self.lp.FOOTPRINT_MARGIN_GB)
                  / self.lp.OCCUPANCY_RATIO),
            "加载预算必须**由**机侧上限换算而来 ⇒⇒ 不许再写死一个数",
        )

    def test_cli_accounts_for_loading_models(self):
        """CLI 的「已加载」集合必须包含**正在加载**的模型(pid 文件)⇒ 加载期也占预算。

        没有这条: 代理在常驻守护拉起 coding 的那 90 秒里看不到 coding ⇒
        预算低估 ⇒ 两条加载路径同时放行 ⇒ 内存峰值失控。
        """
        with tempfile.TemporaryDirectory() as td:
            (pathlib.Path(td) / "coding.pid").write_text(str(os.getpid()), encoding="utf-8")
            # coding(24GB) 正在加载 + 想再加载 coding-fast(35GB) = 59GB > 25GB ⇒ 拒绝
            self.assertEqual(self._run("coding-fast", budget=25, run_dir=td), 1)
            # 目标本身很小也一样拒: vision(5GB) ⇒ 24 + 5 = 29GB > 25GB ⇒ 拒绝
            # (只按端口判定的话这两个都会放行 ⇒ 加载窗口不占预算)
            self.assertEqual(self._run("vision", budget=25, run_dir=td), 1)


class ResidentGuardTests(unittest.TestCase):
    """常驻守护: 拉起前必须过预算闸门; 回收/保活必须依赖真实的 health 退出码。"""

    @classmethod
    def setUpClass(cls):
        cls.src = (LAUNCHD_DIR / "run-resident.sh").read_text(encoding="utf-8")

    def test_resident_asks_budget_before_serving(self):
        """判定必须发生在 `omlx serve` 之前 —— 之后就来不及了。"""
        check = self.src.find("load_check ")
        serve = self.src.find('$CLI_RUN serve "$key"')
        self.assertGreater(check, 0, "常驻守护没问预算")
        self.assertGreater(serve, 0, "常驻守护里找不到 omlx serve 调用")
        self.assertLess(check, serve, "预算判定必须发生在拉起模型之前")

    def test_resident_uses_the_shared_planner(self):
        """用的是仓内真源那份守卫, 不是脚本里另写一套算账逻辑。"""
        self.assertIn("omlx_loadplan.py", self.src)
        self.assertIn("--budget-gb", self.src)

    def test_resident_does_not_hardcode_a_second_budget(self):
        """⚠ 2026-12-10 订正(台账 §0.58): 原来这里**写死 72** ⇒⇒ 与模块默认值成了**两份**
        ⇒⇒ 改了模块这边不跟着改 ⇒⇒ 口径分叉(与「CRON_BACKED_SCRIPTS 硬编码」同族的病)
        ⇒⇒ 而且重标定后(72 → 42)它会**悄悄用回旧值**。
        ⇒ ⇒ 预算必须**只**来自 omlx_loadplan.DEFAULT_BUDGET_GB。"""
        self.assertNotIn("OMLX_LOAD_BUDGET_GB:-72", self.src,
                         "常驻守护不许再写死一份预算 ⇒⇒ 只认模块的 DEFAULT_BUDGET_GB")
        self.assertIn("omlx_loadplan.DEFAULT_BUDGET_GB", self.src,
                      "预算必须从模块默认值派生")

    def test_resident_relies_on_health_exit_code(self):
        """保活/回收两个分支都靠 health 的**退出码** ⇒ 依赖 cmd_health 说实话。"""
        self.assertIn('if $CLI_RUN health "$key" >/dev/null 2>&1; then', self.src)

    def test_resident_keeps_its_existing_contract(self):
        """别把既有行为改坏了: 常驻集来自 models.json、回收靠 last-*.ts 时间戳。"""
        self.assertIn("autopilot", self.src)
        self.assertIn("last-$key.ts", self.src)


class DaemonPlistTests(unittest.TestCase):
    """系统域作业的 plist 不变量。"""

    def _render(self, name: str) -> dict:
        text = (DAEMON_DIR / name).read_text(encoding="utf-8")
        text = (text.replace("__HOME__", "/Users/x")
                    .replace("__OMLX_ROOT__", "/Volumes/Model/omlx")
                    .replace("__USER__", "x"))
        return plistlib.loads(text.encode())

    def test_plists_parse(self):
        for job in JOBS:
            d = self._render(f"com.omlx.{job}.plist")
            self.assertEqual(d["Label"], f"com.omlx.{job}")

    def test_jobs_run_as_the_login_user(self):
        """作业以 UserName 降权运行(它要读用户 ~/.ssh 里的 forced-command 私钥)。"""
        for job in JOBS:
            d = self._render(f"com.omlx.{job}.plist")
            self.assertIn("UserName", d, job)
            self.assertNotEqual(d["UserName"], "root", job)

    def test_logs_go_to_var_log_omlx(self):
        """日志必须落在 /var/log/omlx —— 降权后的作业只能写自己有权写的目录。"""
        for job in JOBS:
            d = self._render(f"com.omlx.{job}.plist")
            for key in ("StandardOutPath", "StandardErrorPath"):
                self.assertTrue(d[key].startswith("/var/log/omlx/"),
                                f"{job} 的 {key} 不在 /var/log/omlx: {d[key]}")

    def test_jobs_start_via_localhost_ssh(self):
        """真实进程必须经 sshd 派生(launchd 直生的进程读不了外接卷内容)。"""
        for job in JOBS:
            d = self._render(f"com.omlx.{job}.plist")
            args = " ".join(d["ProgramArguments"])
            self.assertIn("ssh", args, job)
            self.assertIn("localhost", args, job)

    def test_jobs_have_no_session_type_restriction(self):
        """不能有 LimitLoadToSessionType —— 图形域不存在时作业就永远不加载。"""
        for job in JOBS:
            text = (DAEMON_DIR / f"com.omlx.{job}.plist").read_text(encoding="utf-8")
            self.assertNotIn("LimitLoadToSessionType", text, job)


class OccupiedKeysTests(unittest.TestCase):
    """预算口径 = {端口在听} ∪ {正在加载}。

    2026-12-06 查出来的真缺口: `omlx serve` 是 Popen 之后**立刻**写 pid 文件,
    而端口要 60-90 秒后才监听(权重加载)。只按端口判定 ⇒ "正在加载"的那 90 秒里
    它不占预算 ⇒ 按需代理与常驻守护会**同时**放行 ⇒ 内存峰值被低估
    ⇒ 正是 2026-12-04/05 内核 panic 的形态。
    """

    @classmethod
    def setUpClass(cls):
        cls.lp = _load_module("omlx_loadplan_occupied", LOADPLAN)

    def test_model_with_listening_port_is_occupied(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        self.addCleanup(srv.close)
        models = {"m": {"port": srv.getsockname()[1]}}
        self.assertIn("m", self.lp.occupied_keys(models, None, "127.0.0.1"))

    def test_loading_model_is_occupied_even_before_port_opens(self):
        """pid 文件在、进程活着 ⇒ 正在加载 ⇒ 必须占预算。"""
        with tempfile.TemporaryDirectory() as td:
            (pathlib.Path(td) / "coding.pid").write_text(str(os.getpid()), encoding="utf-8")
            models = {"coding": {"port": _closed_port()}}
            self.assertIn("coding", self.lp.occupied_keys(models, td, "127.0.0.1"))

    def test_stale_pid_file_is_not_occupied(self):
        """进程已死的 pid 文件 ⇒ 不计入(否则预算虚高 ⇒ 误拒加载)。"""
        with tempfile.TemporaryDirectory() as td:
            (pathlib.Path(td) / "coding.pid").write_text(str(_dead_pid()), encoding="utf-8")
            models = {"coding": {"port": _closed_port()}}
            self.assertNotIn("coding", self.lp.occupied_keys(models, td, "127.0.0.1"))

    def test_unknown_key_pid_file_is_not_occupied(self):
        """pid 文件的 key 不在模型表里 ⇒ 不计入(不能凭空占预算)。"""
        with tempfile.TemporaryDirectory() as td:
            (pathlib.Path(td) / "ghost.pid").write_text(str(os.getpid()), encoding="utf-8")
            models = {"coding": {"port": _closed_port()}}
            self.assertNotIn("ghost", self.lp.occupied_keys(models, td, "127.0.0.1"))

    def test_unreadable_pid_file_is_not_occupied(self):
        """pid 文件读不出来 ⇒ 不计入(不能因为垃圾文件拒绝一切加载)。"""
        with tempfile.TemporaryDirectory() as td:
            (pathlib.Path(td) / "coding.pid").write_text("not-a-pid", encoding="utf-8")
            models = {"coding": {"port": _closed_port()}}
            self.assertNotIn("coding", self.lp.occupied_keys(models, td, "127.0.0.1"))

    def test_missing_run_dir_is_tolerated(self):
        """run_dir 不存在(盘没挂)⇒ 只按端口判定, 不能抛异常。"""
        models = {"coding": {"port": _closed_port()}}
        self.assertEqual(self.lp.occupied_keys(models, "/nope/run", "127.0.0.1"), [])


class ProxyAccountingTests(unittest.TestCase):
    """代理的预算口径必须与常驻守护、CLI **同源**(同一个 occupied_keys)。"""

    @classmethod
    def setUpClass(cls):
        cls.src = (OMLX_DIR / "bin" / "omlx-autostart").read_text(encoding="utf-8")

    def test_proxy_imports_the_shared_accounting(self):
        self.assertIn("from omlx_loadplan import plan_load, occupied_keys", self.src)

    def test_proxy_uses_occupied_keys_not_port_only(self):
        self.assertIn("occupied_keys(MODELS, RUN_DIR, HOST)", self.src)
        self.assertNotIn("def listening(", self.src,
                         "代理里还留着自己那套「端口在听」判定 ⇒ 与守卫口径分叉")

    def test_proxy_still_fails_closed_without_the_guard(self):
        """守卫缺失 ⇒ 拒绝加载(不放行)。"""
        self.assertIn("plan_load is None", self.src)
        self.assertIn("拒绝加载", self.src)


class DaemonHygieneTests(unittest.TestCase):
    """常驻作业的卫生 —— 孤儿自检 / 单实例守卫 / 断连不刷 traceback。

    2026-12-06 实测: launchd 的 bootout 只杀掉作业的 ssh 客户端, 而这三个 runner
    是 sshd 以 forced command 派生的 ⇒ 客户端一死, 进程被 re-parent 到 pid 1 并
    **继续跑**(实测留下一个孤儿常驻守护)。所以要自己认得出"我已成孤儿"。
    """

    def test_resident_has_single_instance_guard(self):
        src = (LAUNCHD_DIR / "run-resident.sh").read_text(encoding="utf-8")
        self.assertIn("acquire_single_instance", src)
        self.assertIn("LOCK_DIR", src)
        self.assertIn("已有实例在跑", src)

    def test_runners_detect_orphans(self):
        for name in ("run-autostart.sh", "run-gateway.sh", "run-resident.sh"):
            src = (LAUNCHD_DIR / name).read_text(encoding="utf-8")
            self.assertIn("ppid", src, name)
            self.assertIn("孤儿", src, name)

    def test_proxy_swallows_client_disconnect(self):
        """客户端提前断开不该把整段 traceback 打进 stderr(日志会被撑大)。"""
        src = (OMLX_DIR / "bin" / "omlx-autostart").read_text(encoding="utf-8")
        self.assertIn("BrokenPipeError", src)
        self.assertIn("_safe_proxy", src)


def _extract_shell_function(src: str, name: str) -> str:
    """从 shell 脚本里取出**一个函数定义**(到顶格 '}' 为止) —— 用来真跑它。"""
    out, capturing = [], False
    for line in src.splitlines():
        if line.startswith(f"{name}() {{"):
            capturing = True
        if capturing:
            out.append(line)
            if line == "}":
                break
    if not out:
        raise AssertionError(f"脚本里找不到函数 {name}")
    return "\n".join(out)


class ResidentExitCodeContractTests(unittest.TestCase):
    """⚠ 常驻守护的**退出码**就是 launchd 的「还要不要拉我」的信号(台账 §0.58)。

    作业的 KeepAlive 是 **KeepAlive{SuccessfulExit=false}** ⇒⇒
    **退出码 0 = 「正常结束」⇒⇒ launchd 从此不再拉起它**; 非 0 ⇒⇒ 会退避后继续拉。

    ⚠⚠⚥ 2026-12-10 18:0x 实测踩过的坑: 重启守护时, 新实例撞上**还没退场的旧实例**
      ⇒⇒ 旧分支以 0 退出 ⇒⇒ launchd 认定「正常结束」⇒⇒ **不再拉**;
      旧实例随后自己退场 ⇒⇒ 结果**一个守护都没在跑**, 只能靠人工 kickstart 救回。
    ⇒⇒ 所以「**我不是那个在跑的守护**」的分支一律必须退**非 0**;
      唯一保留退 0 的是「卷没挂载」—— 那是**刻意**等 WatchPaths 再触发的正常退出。

    本测试**真跑**脚本(不是文本断言)⇒⇒ 退出码是实测的, 不是推断的。
    """

    SCRIPT = LAUNCHD_DIR / "run-resident.sh"

    @classmethod
    def setUpClass(cls):
        cls.src = cls.SCRIPT.read_text(encoding="utf-8")

    def _run_function(self, func: str, lock_dir: str, timeout: int = 20):
        """把某个函数单独喂给 sh 跑一遍 ⇒⇒ 返回 (rc, stdout)。"""
        body = _extract_shell_function(self.src, func)
        script = f"{body}\nLOCK_DIR={lock_dir}\n{func}\n"
        proc = subprocess.run(["sh", "-c", script], capture_output=True, text=True,
                              timeout=timeout)
        return proc.returncode, proc.stdout + proc.stderr

    def test_lock_held_by_a_live_pid_exits_non_zero(self):
        """锁被**活着的** pid 占着 ⇒⇒ 我不是那个守护 ⇒⇒ 必须退**非 0**。"""
        with tempfile.TemporaryDirectory() as td:
            lock = os.path.join(td, "lock.d")
            os.mkdir(lock)
            # 本测试进程自己的 pid 一定是"活着的" ⇒ 走「已有实例在跑」那条分支
            with open(os.path.join(lock, "pid"), "w", encoding="utf-8") as f:
                f.write(str(os.getpid()))
            rc, out = self._run_function("acquire_single_instance", lock)
        self.assertNotEqual(rc, 0,
                            f"锁被占着却退 0 ⇒⇒ launchd 会认为「正常结束」⇒⇒ "
                            f"守护永久变暗; 输出={out!r}")
        self.assertIn("已有实例在跑", out)

    def test_lock_acquisition_failure_exits_non_zero(self):
        """锁取不到(mkdir 一直失败)⇒⇒ 我不是那个守护 ⇒⇒ 必须退**非 0**。"""
        with tempfile.TemporaryDirectory() as td:
            # LOCK_DIR 指向一个**普通文件** ⇒ mkdir 必然失败(ENOTDIR)⇒⇒
            # 走到「取锁失败」那条分支(与 root 无关, 不靠权限制造失败)。
            lock = os.path.join(td, "not-a-dir")
            with open(lock, "w", encoding="utf-8") as f:
                f.write("x")
            rc, out = self._run_function("acquire_single_instance", lock)
        self.assertNotEqual(rc, 0,
                            f"取锁失败却退 0 ⇒⇒ 同上, launchd 会永久放弃这个作业; 输出={out!r}")
        self.assertIn("取锁失败", out)

    def test_volume_not_mounted_still_exits_zero(self):
        """「卷没挂载」是**刻意**的正常退出 ⇒⇒ 必须**保持退 0**。

        这条是本组用例的另一半: 把所有分支都改成非 0 是过度修正 ——
        卷没挂载时 launchd 不该反复拉(该由 WatchPaths 在盘回来时再触发)。
        """
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ)
            env["OMLX_ROOT"] = os.path.join(td, "no-such-volume")
            env["OMLX_LOAD_BUDGET_GB"] = "42"
            proc = subprocess.run(["sh", str(self.SCRIPT)], capture_output=True,
                                  text=True, timeout=60, env=env)
        self.assertEqual(proc.returncode, 0,
                         f"卷没挂载应当退 0(等 WatchPaths 再触发); 实际 {proc.returncode}; "
                         f"输出={(proc.stdout + proc.stderr)[:400]!r}")

    def test_plist_keepalive_is_the_contract_this_rests_on(self):
        """把 launchd 那一侧的契约也钉住: SuccessfulExit=false ⇒⇒ 退出码 0 = 不再拉。

        ⚠ 若哪天有人把 KeepAlive 改成 true(或删掉 SuccessfulExit),
          「退出码 = 还要不要拉我」这个前提就变了 ⇒⇒ 本组用例的语义要跟着重写。
        """
        plist = (DAEMON_DIR / "com.omlx.resident.plist").read_bytes()
        parsed = plistlib.loads(plist)
        self.assertEqual(parsed["KeepAlive"], {"SuccessfulExit": False},
                         "作业的 KeepAlive 契约变了 ⇒⇒ 退出码语义要重新对齐")


    def test_proxy_keeps_streaming_semantics(self):
        """别把断连处理改成"吞掉真正的错误"。"""
        src = (OMLX_DIR / "bin" / "omlx-autostart").read_text(encoding="utf-8")
        self.assertIn("except (BrokenPipeError, ConnectionResetError):", src)
        self.assertIn('f"http://{HOST}:{port}/{rest}"', src)


class GatewayExitCodeContractTests(unittest.TestCase):
    """⚠ 网关守护的**退出码**就是 launchd 的「还要不要拉我」的信号(台账 §0.58 / §0.60)。

    作业 com.omlx.gateway 的 KeepAlive 是 **KeepAlive{SuccessfulExit=false}** ⇒⇒
    → **退出码 0 = 「正常结束」⇒⇒ launchd 从此不再拉起它**; 非 0 ⇒⇒ 会退避后继续拉(30 s)。

    ⚠⚠⚥ 为什么网关也必须守同一条契约(2026-12-10 实测与推演同源):
      「我不是那个在跑的守护」/「我起不来」的分支退 0 ⇒⇒ 等于**骗 launchd 说「没事」**
      ⇒⇒ 网关作业**永久变暗**, 而且 WatchPaths 只盯 conf/models.json、**不盯网关配置**
      ⇒⇒ 没有第二次触发 ⇒⇒ 只能靠人工 kickstart 救回。
    ⇒⇒ 唯一保留退 0 的是「卷没挂载」—— 那是**刻意**等 WatchPaths 再触发的正常退出。

    本测试**真跑**脚本(不是文本断言)⇒⇒ 退出码是实测的。
    ⚠ 为不碰真机: PATH 里塞 `lsof` 替身(不输出)⇒ 脚本就不会去 kill 真的 :4000 监听者;
      `litellm` 用一个假二进制替身 ⇒ 不会真的起网关。
    """

    SCRIPT = LAUNCHD_DIR / "run-gateway.sh"

    def _sandbox(self, td, *, with_config=True, ps_says_one=False):
        """搭一个假的 OMLX_ROOT + PATH 替身 ⇒⇒ 返回 (env, 替身目录)。"""
        root = pathlib.Path(td) / "volume"
        (root / "gateway" / "venv" / "bin").mkdir(parents=True, exist_ok=True)
        if with_config:
            (root / "gateway" / "litellm-config.yaml").write_text("model_list: []\n",
                                                                 encoding="utf-8")
        fake_litellm = root / "gateway" / "venv" / "bin" / "litellm"
        fake_litellm.write_text("#!/bin/sh\necho FAKE-LITELLM-STARTED\nexit 0\n",
                                encoding="utf-8")
        fake_litellm.chmod(0o755)
        shim = pathlib.Path(td) / "shim"
        shim.mkdir()
        # ⚠ lsof 替身: 不输出 ⇒ 脚本认为没有残留 :4000 ⇒ 不会 kill 任何真进程
        (shim / "lsof").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        (shim / "lsof").chmod(0o755)
        if ps_says_one:
            # ⚠ ps 替身: 让脚本以为自己是孤儿(父进程=1)
            (shim / "ps").write_text("#!/bin/sh\necho 1\n", encoding="utf-8")
            (shim / "ps").chmod(0o755)
        env = dict(os.environ)
        env["PATH"] = f"{shim}:{env.get('PATH', '')}"
        env["OMLX_ROOT"] = str(root)
        return env, root

    def test_orphan_branch_exits_non_zero(self):
        """⚠⚠ 孤儿分支(父进程=1)⇒⇒ 我不是那个在跑的 ⇒⇒ 必须退**非 0**。"""
        with tempfile.TemporaryDirectory() as td:
            env, _ = self._sandbox(td, ps_says_one=True)
            proc = subprocess.run(["sh", str(self.SCRIPT)], capture_output=True,
                                  text=True, timeout=60, env=env)
        out = proc.stdout + proc.stderr
        self.assertIn("孤儿", out, f"没走到孤儿分支; 输出={out!r}")
        self.assertNotEqual(proc.returncode, 0,
                            f"孤儿分支退 0 ⇒⇒ launchd 认定「正常结束」⇒⇒ 网关永久变暗; 输出={out!r}")

    def test_missing_gateway_config_exits_non_zero(self):
        """⚠⚠ 缺网关配置 ⇒⇒ 我起不来 ⇒⇒ 必须退**非 0**(WatchPaths 不盯它, 退 0 就是永久变暗)。"""
        with tempfile.TemporaryDirectory() as td:
            env, _ = self._sandbox(td, with_config=False)
            proc = subprocess.run(["sh", str(self.SCRIPT)], capture_output=True,
                                  text=True, timeout=60, env=env)
        out = proc.stdout + proc.stderr
        self.assertIn("缺网关配置", out, f"输出里没看到缺配置的分支; 输出={out!r}")
        self.assertNotEqual(proc.returncode, 0,
                            f"缺配置却退 0 ⇒⇒ launchd 不再拉 ⇒⇒ 网关永久变暗; 输出={out!r}")

    def test_volume_not_mounted_still_exits_zero(self):
        """「卷没挂载」是**刻意**的正常退出 ⇒⇒ 必须**保持退 0**(等 WatchPaths 再触发)。"""
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ)
            env["OMLX_ROOT"] = os.path.join(td, "no-such-volume")
            proc = subprocess.run(["sh", str(self.SCRIPT)], capture_output=True,
                                  text=True, timeout=60, env=env)
        self.assertEqual(proc.returncode, 0,
                         f"卷没挂载应当退 0; 实际 {proc.returncode}; "
                         f"输出={(proc.stdout + proc.stderr)[:400]!r}")

    def test_normal_path_actually_starts_the_gateway(self):
        """⚠ 正控: 正常路径必须真的把网关拉起来 ⇒⇒ 否则上面几条可能只是「提前退 0」。"""
        with tempfile.TemporaryDirectory() as td:
            env, _ = self._sandbox(td)
            proc = subprocess.run(["sh", str(self.SCRIPT)], capture_output=True,
                                  text=True, timeout=60, env=env)
        out = proc.stdout + proc.stderr
        self.assertIn("FAKE-LITELLM-STARTED", out,
                      f"正常路径没有真的起网关(可能提前退了); 输出={out!r}")

    def test_plist_keepalive_is_the_contract_this_rests_on(self):
        """把 launchd 那一侧的契约也钉住: SuccessfulExit=false ⇒⇒ 退出码 0 = 不再拉。"""
        plist = (DAEMON_DIR / "com.omlx.gateway.plist").read_bytes()
        parsed = plistlib.loads(plist)
        self.assertEqual(parsed["KeepAlive"], {"SuccessfulExit": False},
                         "网关作业的 KeepAlive 契约变了 ⇒⇒ 退出码语义要重新对齐")


class SyncScriptTests(unittest.TestCase):
    """部署脚本的不变量 —— 2026-12-06 那次"全灭"就漏在这里。"""

    @classmethod
    def setUpClass(cls):
        cls.src = SYNC.read_text(encoding="utf-8")

    def test_check_mode_also_compares_the_home_runner_scripts(self):
        """⚠⚠⚥ check 模式必须**也比对**那三个 runner(2026-12-10 补)。

        为什么: 三个 runner 装在**家目录**(launchd 能读 home, 但读不了外接卷)
        ⇒⇒ 它们不在卷上的 FILES 清单里 ⇒⇒ 以前 push 会写、**check 从不查**
        ⇒⇒ 结果「run-resident.sh 里写死了 72」这个漂移能**潜伏四天没人知道**。
        ⇒⇒ **只写不查 = 假的声明化** ⇒⇒ check 与 push 必须是同一份清单。
        """
        for runner in ("run-autostart.sh", "run-gateway.sh", "run-resident.sh"):
            self.assertIn(runner, self.src, runner)
        # 清单必须被 check 与 push **共用**(同一个 RUNNERS 数组), 不能各写一份
        self.assertIn("RUNNERS=(", self.src)
        self.assertIn('for r in "${RUNNERS[@]}"', self.src)
        # check 模式里也要出现它 ⇒⇒ 断言它在 check 分支内
        check_branch = self.src.split('if [ "$MODE" = "check" ]; then', 1)[-1].split(
            "\nfi\n", 1)[0]
        self.assertIn('${RUNNERS[@]}', check_branch,
                      "runner 的漂移比对必须落在 check 分支里")

    def test_sync_fixes_log_dir_ownership(self):
        """日志目录属主必须被设成作业的 UserName。

        launchd 降权之后才开日志文件 ⇒ 目录不可写 ⇒ 78: EX_CONFIG ⇒ 三个作业全灭。
        """
        self.assertIn("/var/log/omlx", self.src)
        self.assertIn("install -d", self.src)
        self.assertRegex(self.src, r"install -d[^\n]*-o '?\$?\{?REMOTE_USER")

    def test_sync_verifies_jobs_are_actually_running(self):
        """装完必须看 PID, 不能只看"已加载"。"""
        self.assertIn("launchctl list", self.src)
        self.assertIn("pid=", self.src)

    def test_sync_checks_jobs_in_the_system_domain(self):
        """作业在 system 域 —— 用 gui 域去查永远查不到(gui/501 在无图形登录时不存在)。"""
        self.assertIn("system/$plist", self.src)
        self.assertIn("launchctl list", self.src)
        # 唯一允许出现 gui 域的地方是"撤掉图形域副本"那一步清理动作(注释不算)
        for line in self.src.splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if "gui/" in stripped:
                self.assertIn("bootout", stripped, f"意外的 gui 域引用: {stripped}")

    def test_sync_check_mode_flags_dark_jobs(self):
        """--check 模式必须把"已加载但没在跑"判成漂移。"""
        self.assertIn("DARK", self.src)
        self.assertIn("BADLOG", self.src)

    def test_sync_prints_the_right_proxy_probe(self):
        """:9000 是按需自启代理, API 形状是 /<key>/v1/... —— 不是 /v1/models。"""
        self.assertIn("http://127.0.0.1:9000/coding/v1/models", self.src)
        self.assertNotIn("http://127.0.0.1:9000/v1/models", self.src)


class SinglePlistSourceTests(unittest.TestCase):
    """三个作业只能有一套 plist —— 旧的图形域副本已删(双真源 = 迟早装错)。"""

    def test_no_plists_left_in_the_gui_domain_dir(self):
        leftovers = sorted(p.name for p in (OMLX_DIR / "launchd").glob("*.plist"))
        self.assertEqual(leftovers, [],
                         f"launchd/ 里还留着图形域 plist: {leftovers}")

    def test_system_domain_plists_are_complete(self):
        names = sorted(p.name for p in (OMLX_DIR / "launchd-daemon").glob("*.plist"))
        self.assertEqual(names, ["com.omlx.autostart.plist",
                                  "com.omlx.gateway.plist",
                                  "com.omlx.resident.plist"])


class ReadmeTests(unittest.TestCase):
    """README 不能漂回旧的部署模型与旧探针形状。"""

    @classmethod
    def setUpClass(cls):
        cls.src = (OMLX_DIR / "README.md").read_text(encoding="utf-8")

    def test_readme_points_at_the_system_domain_plists(self):
        self.assertIn("launchd-daemon/com.omlx.*.plist", self.src)
        self.assertIn("/Library/LaunchDaemons/", self.src)
        self.assertNotIn("launchd/com.omlx.autostart.plist", self.src)
        self.assertNotIn("launchd/com.omlx.gateway.plist", self.src)

    def test_readme_uses_the_right_proxy_probe(self):
        self.assertIn("http://127.0.0.1:9000/coding/v1/models", self.src)
        self.assertNotIn("http://127.0.0.1:9000/v1/models", self.src)

    def test_readme_records_the_log_dir_ownership_rule(self):
        """日志目录属主这条坑必须留在文档里(它是 2026-12-06 三个作业全灭的根因)。"""
        self.assertIn("/var/log/omlx", self.src)
        self.assertIn("EX_CONFIG", self.src)


if __name__ == "__main__":
    unittest.main()
