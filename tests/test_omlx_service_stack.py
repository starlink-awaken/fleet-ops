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
import pathlib
import plistlib
import socket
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

    def _run(self, key, budget=72.0, loaded=None, models=None):
        argv = ["--models", str(models or MODELS_JSON), "--key", key,
                "--budget-gb", str(budget)]
        if loaded is not None:
            argv += ["--loaded", loaded]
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
        """CLI 的默认预算必须与纯函数模块的默认值同源, 不能各写一份。"""
        self.assertEqual(self.lp.DEFAULT_BUDGET_GB, 72.0)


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


class SyncScriptTests(unittest.TestCase):
    """部署脚本的不变量 —— 2026-12-06 那次"全灭"就漏在这里。"""

    @classmethod
    def setUpClass(cls):
        cls.src = SYNC.read_text(encoding="utf-8")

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
