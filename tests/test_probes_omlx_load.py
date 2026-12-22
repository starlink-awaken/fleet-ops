"""probes.d/omlx_load.sh 的口径契约(加载态观测)。

背景(2026-12-06 复核轮): 2026-12-04/05 unit-mac-04 那七次内核 panic 的根因是
"多个模型**同时**被加载 ⇒ 128 GB 被打干"。守卫(omlx_loadplan)按【权重】口径拦,
但"权重 GB"与"整机占用 GB"不是一回事(实测 68 GB 权重 ≈ 108 GB 实际占用 ⇒
swap 用到 90.7%)⇒ 面板上必须能看见**当前占着多少、正在加载几个**。

本测试锁住:
  ① 片段契约(POSIX sh / 不用 exit / 不往 stderr 写 / 键名合法 / 有封顶);
  ② **没注册的键会被 parse_probe 静默丢弃** ⇒ 片段能产出的键必须在
     config/metrics.toml 里注册(采集面扩展三步法的第 2 步);
  ③ 告警链路闭环: thresholds.toml 有组 → collect.py 有 check 映射 →
     hawkui/thresholds.py 有 CHECK_TO_METRIC → hawkui/domains.py 有单位;
  ④ 不是 oMLX 的机器上必须**整段不输出**(拿 0 冒充"没占内存"比不采更坏);
  ⑤ 封顶: 解释器挂死 ⇒ 有界返回且整行不输出。
"""
import json
import os
import pathlib
import platform
import subprocess
import sys
import tempfile
import time
import unittest

REPO = pathlib.Path(__file__).resolve().parent.parent
PROBE = REPO / "probes.d" / "omlx_load.sh"
METRICS = REPO / "config" / "metrics.toml"
THRESHOLDS = REPO / "config" / "thresholds.toml"
SYSTEM = platform.system()

# 探针能产出的键(与片段里的 --report 输出一一对应)
PROBE_KEYS = ("omlx_loaded_models", "omlx_loading_models", "omlx_loaded_gb",
              "omlx_budget_gb", "omlx_load_headroom_gb")
# 需要告警的两个(check 名 → 指标)
ALERT_CHECKS = {"omlx_load": "omlx_loaded_gb", "omlx_loading": "omlx_loading_models"}

# 假解释器: **真跑 python**, 只把解释器路径换成测试里的那个 ——
#   这样 argparse 的契约(--models 必填等)会被真正验证到。
#   ⚠ 不能用一个只会 cat 固定输出的假货: 那样探针漏传参数也会"绿"(2026-12-06 实踩)。
FAKE_PY = """#!/bin/sh
exec "{python}" "$@"
"""
# 假解释器: 挂死(测封顶)
HANGING_PY = """#!/bin/sh
exec sleep 600 2>/dev/null
"""


def parse_keys(stdout):
    out = {}
    for line in stdout.splitlines():
        if "=" in line:
            k, _, v = line.partition("=")
            out[k.strip()] = v.strip()
    return out


def run_probe(env=None):
    return subprocess.run(["sh", str(PROBE)], capture_output=True, text=True,
                          timeout=20, env=env)


def fake_env(tmp, py_body):
    """造一个临时 OMLX_ROOT + 假解释器, 返回 env。

    假解释器默认是"真跑 python"(只换路径)⇒ 探针的参数契约会被真实验证。

    ⚠ fixture 必须与**机器环境**无关(2026-12-06 在中枢 unit-mac-03 实踩):
      仓内 models.json 的槽位端口是 8081-8089 / 8181-8194, 而别的机器上可能正好
      有别的服务在听这些端口(实测: 中枢的 **8083** 在听)⇒ 片段把它算成"已加载"
      ⇒ "应当 0 个已加载"的断言在那台机上假红。
      同样, `run_dir` 指向 /Volumes/Model/omlx/run ⇒ 在 unit-mac-04 本机上就有 pid 文件
      ⇒ "应当 0 个正在加载"的断言在那边也会假红。
    ⇒ 这里把副本改成: 所有槽位端口 = 0(端口 0 永远不可能在听, 且连接是**瞬时**拒绝,
      不会像 127.0.0.2 那样挂到超时 —— 实测 127.0.0.2 的 connect 会挂满超时!)、
      run_dir 指到临时空目录。⇒ 任何机器上都是 0/0。
    """
    root = pathlib.Path(tmp) / "omlx"
    (root / "bin").mkdir(parents=True)
    (root / "conf").mkdir(parents=True)
    (root / "run").mkdir(parents=True)
    # 探针会调 <root>/bin/omlx_loadplan.py —— 这里放守卫模块的真身(仓内那份),
    # 让 --report 的真实输出被跑出来。
    (root / "bin" / "omlx_loadplan.py").write_text(
        (REPO / "hosts" / "unit-mac-04" / "omlx" / "bin" / "omlx_loadplan.py").read_text(
            encoding="utf-8"))
    conf = json.loads(
        (REPO / "hosts" / "unit-mac-04" / "omlx" / "conf" / "models.json").read_text(
            encoding="utf-8"))
    for entry in conf.get("models", {}).values():
        if isinstance(entry, dict) and "port" in entry:
            entry["port"] = 0
    conf["run_dir"] = str(root / "run")
    (root / "conf" / "models.json").write_text(
        json.dumps(conf, ensure_ascii=False, indent=2), encoding="utf-8")
    py = pathlib.Path(tmp) / "fake-python"
    py.write_text(py_body.format(python=sys.executable))
    py.chmod(0o755)
    env = dict(os.environ, OMLX_ROOT=str(root), OMLX_PY=str(py))
    return env


def _loadplan_default_budget():
    """守卫模块的默认加载预算(GB)—— 探针跑的就是它 ⇒ ⇒ 断言不许写死一份。"""
    import importlib.util
    path = REPO / "hosts" / "unit-mac-04" / "omlx" / "bin" / "omlx_loadplan.py"
    spec = importlib.util.spec_from_file_location("omlx_loadplan_probe_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.DEFAULT_BUDGET_GB


class ProbeContractTests(unittest.TestCase):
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

    def test_probe_writes_nothing_to_stderr(self):
        self.assertEqual(self.proc.stderr.strip(), "",
                         f"探针往 stderr 写了东西: {self.proc.stderr!r}")

    def test_probe_output_keys_are_legal_metric_names(self):
        for key in self.keys:
            self.assertRegex(key, r"^[a-z0-9_]+$", f"非法指标名: {key}")

    def test_non_omlx_host_emits_nothing(self):
        """不是 oMLX 主机 ⇒ 整段不输出。

        绝不能拿 0 冒充"没有模型在跑" —— 那会让面板显示"内存很空",
        而机器上其实正满着(这正是 2026-12-06 要加观测的原因)。
        """
        if SYSTEM != "Darwin":
            self.assertEqual(self.keys, {}, "非 Darwin 分支不许产出任何键")
            return
        # 本机(MBP)没挂那个卷 ⇒ 天然走"不是 oMLX 主机"这条路
        if not pathlib.Path("/Volumes/Model/omlx/conf/models.json").is_file():
            self.assertEqual(self.keys, {},
                             f"不是 oMLX 主机却产出了键: {self.keys}")

    def test_report_path_is_hermetic(self):
        """正路: 用临时 OMLX_ROOT + 真跑 python 的假解释器 ⇒ 键与值都要出来。

        ⚠ 假解释器必须**真跑 python**: 否则探针漏传参数(--models 必填)也会"绿"。
        ⚠ fixture 的端口必须是 0、run_dir 必须是临时空目录 ⇒ 见 fake_env 的注释:
           否则本机若正好有服务在听仓内 models.json 的那些端口(实测中枢的 8083),
           "应当 0 个已加载"的断言就会假红。
        """
        if SYSTEM != "Darwin":
            self.skipTest("片段只在 Darwin 分支产出")
        with tempfile.TemporaryDirectory() as tmp:
            env = fake_env(tmp, FAKE_PY)
            proc = run_probe(env)
            keys = parse_keys(proc.stdout)
            for key in PROBE_KEYS:
                self.assertIn(key, keys, f"探针没产出 {key}: {proc.stdout!r} {proc.stderr!r}")
            # ⚠ 预算不许写死 ⇒ ⇒ 从守卫模块的默认值取(它自己也是推导出来的)
            expected_budget = "%.0f" % _loadplan_default_budget()
            self.assertEqual(keys["omlx_budget_gb"], expected_budget)
            # fixture 的槽位端口全是 0 ⇒ 不可能有东西在听 ⇒ 占用必为 0
            self.assertEqual(keys["omlx_loaded_models"], "0")
            self.assertEqual(keys["omlx_loading_models"], "0")
            self.assertEqual(keys["omlx_loaded_gb"], "0")
            self.assertEqual(keys["omlx_load_headroom_gb"], expected_budget)


class MachineCeilingKeyTests(unittest.TestCase):
    """机侧内存上限那条线要能从探针**流到**采集面(2026-12-10, 台账 §0.58)。

    ⚠ 为什么要有这条: 仓内 README / run-resident.sh 都写着「机侧
      memory_guard_custom_ceiling_gb=80」⇒⇒ 但线上实值是 0.0 + tier=balanced
      ⇒⇒ app 重启把它重写回默认 ⇒⇒ 四天没人知道 ⇒⇒ 这个键必须**真的产出**。
    ⚠ 读不到时**整条不输出** ⇒⇒ 不拿 0 冒充「没上限」(读不到 ≠ 没有)。
    """

    def test_key_is_emitted_when_settings_readable(self):
        # ⚠ 片段只在 Darwin 分支产出 ⇒⇒ Linux CI 上整段不输出 ⇒⇒ 这里必须 skip
        #   (2026-12-10 实踩: 漏了这个守卫 ⇒⇒ CI 红而本地绿 ⇒⇒ 又一个「只有一边看得见」的坑)
        if SYSTEM != "Darwin":
            self.skipTest("片段只在 Darwin 分支产出")
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp) / "home"
            (home / ".omlx").mkdir(parents=True)
            (home / ".omlx" / "settings.json").write_text(
                '{"memory": {"memory_guard_custom_ceiling_gb": 80.0}}', encoding="utf-8")
            env = fake_env(tmp, FAKE_PY)
            env["HOME"] = str(home)
            keys = parse_keys(run_probe(env).stdout)
            self.assertEqual(keys.get("omlx_machine_ceiling_gb"), "80.0")

    def test_key_is_absent_when_settings_unreadable(self):
        """⚠ 读不到 ⇒ ⇒ 整条**不输出** ⇒⇒ 采集面据此判「不可判定」而不是「漂移」。"""
        if SYSTEM != "Darwin":
            self.skipTest("片段只在 Darwin 分支产出")
        with tempfile.TemporaryDirectory() as tmp:
            env = fake_env(tmp, FAKE_PY)
            env["HOME"] = str(pathlib.Path(tmp) / "no-such-home")
            keys = parse_keys(run_probe(env).stdout)
            self.assertNotIn("omlx_machine_ceiling_gb", keys,
                             "读不到就不许输出 ⇒⇒ 不拿 0 冒充")

    def test_the_key_is_registered_in_metrics(self):
        """⚠ 没注册的键会被 parse_probe **静默丢弃** ⇒⇒ 必须登记。"""
        raw = (METRICS).read_text(encoding="utf-8")
        self.assertIn("[metrics.omlx_machine_ceiling_gb]", raw)


class ProbeBoundedTests(unittest.TestCase):
    """封顶: 解释器挂死 ⇒ 有界返回 + 整行不输出。"""

    def test_hanging_interpreter_does_not_block_the_probe(self):
        if SYSTEM != "Darwin":
            self.skipTest("片段只在 Darwin 分支产出")
        with tempfile.TemporaryDirectory() as tmp:
            env = fake_env(tmp, HANGING_PY)
            started = time.monotonic()
            proc = run_probe(env)
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 8.0, f"探针耗时 {elapsed:.1f}s, 封顶失效")
            self.assertEqual(parse_keys(proc.stdout), {},
                             f"读不到时必须整行不输出: {proc.stdout!r}")


class RegistrationTests(unittest.TestCase):
    """采集面扩展三步法: 片段 → metrics.toml 注册 → thresholds.toml 告警。"""

    def test_every_probe_key_is_registered(self):
        """没注册的键会被 parse_probe 静默丢弃 ⇒ 片段白跑。"""
        text = METRICS.read_text(encoding="utf-8")
        for key in PROBE_KEYS:
            self.assertIn(f"[metrics.{key}]", text,
                          f"{key} 没在 config/metrics.toml 注册 ⇒ 采集面收不到")

    def test_registered_metrics_have_types(self):
        text = METRICS.read_text(encoding="utf-8")
        for key in PROBE_KEYS:
            block = text.split(f"[metrics.{key}]", 1)[1].split("[", 1)[0]
            self.assertIn("type = ", block, f"{key} 没声明 type")
            self.assertIn("render = ", block, f"{key} 没声明 render")
            self.assertIn("history = ", block, f"{key} 没声明 history")

    def test_alert_metrics_have_threshold_groups(self):
        text = THRESHOLDS.read_text(encoding="utf-8")
        for metric in ALERT_CHECKS.values():
            self.assertIn(f"[{metric}]", text, f"{metric} 没有阈值组 ⇒ 永远不会告警")

    def test_alert_checks_are_wired_end_to_end(self):
        """collect.py → hawkui/thresholds.py → hawkui/domains.py 三处都要有。"""
        # ⚠ hawkui 是子项目(有自己的 pyproject.toml), 不在默认 sys.path。独立 venv 的
        #   pytest 下 REPO 不在 path ⇒ import 失败(2026-12-16 实踩)。局部、可逆地加入,
        #   用完即弹出, 不污染其它用例。
        sys.path.insert(0, str(REPO))
        try:
            import hawkui.domains as domains
            import hawkui.thresholds as thresholds
        finally:
            sys.path.pop(0)

        collect_src = (REPO / "tools" / "collect.py").read_text(encoding="utf-8")
        for check, metric in ALERT_CHECKS.items():
            self.assertIn(f'"{check}"', collect_src,
                          f"collect.py 里没有 {check} 这个 check 映射")
            self.assertEqual(thresholds.CHECK_TO_METRIC.get(check), metric,
                             f"hawkui/thresholds.py 的 CHECK_TO_METRIC 里 {check} 没映射到 {metric}")
            self.assertIn(metric, domains.METRIC_UNITS,
                          f"hawkui/domains.py 的 METRIC_UNITS 缺 {metric} 的单位")

    def test_threshold_group_of_loading_models_is_above_normal_two(self):
        """2 个模型同时加载是正常态(常驻守护启动时 coding 与 reasoning 会重叠),
        阈值必须从 3 起 —— 否则每次开机都 warn。"""
        import tomllib
        data = tomllib.loads(THRESHOLDS.read_text(encoding="utf-8"))
        group = data["omlx_loading_models"]
        self.assertGreaterEqual(group["warn"], 3)
        self.assertGreaterEqual(group["crit"], group["warn"] + 1)

    def test_loaded_gb_threshold_is_below_the_guard_budget(self):
        """权重占用的告警线必须低于守卫预算 —— 否则守卫先拒、面板后响。

        ⚠ 2026-12-10 订正(台账 §0.58): 原来这里**写死 72** ⇒⇒ 预算一改
        (72 → 42)这条断言就只剩"碰巧还成立", 不再约束任何东西。
        现在从守卫模块**派生** —— 预算和告警线只能有同一把尺子。
        """
        import tomllib
        sys.path.insert(0, str(REPO / "hosts" / "unit-mac-04" / "omlx" / "bin"))
        try:
            import omlx_loadplan as guard
        finally:
            sys.path.pop(0)
        data = tomllib.loads(THRESHOLDS.read_text(encoding="utf-8"))
        group = data["omlx_loaded_gb"]
        self.assertLess(group["crit"], guard.DEFAULT_BUDGET_GB)
        self.assertLess(group["warn"], group["crit"])


if __name__ == "__main__":
    unittest.main()
