"""按需加载的内存预算守卫(omlx_loadplan)—— 口径契约。

背景: 2026-12-04/05 unit-mac-04 连续 7 次内核 panic, 报告签名逐字相同:
    "Compressor Info: 100% of segments limit (BAD) with 100 swapfiles and LOW
     swap space" + "panic(cpu 15 …): watchdog timeout: no checkins from
     watchdogd in 93 seconds"。
根因链: 网关把 8 个本地后端都指向 :9000 按需自启代理 ⇒ 代理**同时**加载多个
24-35 GB 的模型 ⇒ 128 GB 被打干 ⇒ 压缩器打满 ⇒ 看门狗断 checkin ⇒ panic。

本测试锁住两件事:
  ① 判定逻辑本身(纯函数, 不碰机器);
  ② 代理脚本真的用上了这个判定(契约测试: 源码里必须有 plan_load 调用与全局加载锁)
     —— 否则改了守卫逻辑却没接上, 不会有任何测试变红。
另有一条"守卫必须真的咬得住"的测试: 网关那 8 个本地后端的权重合计必须超过预算,
否则这条守卫就是摆设。
"""
import importlib.util
import os
import pathlib
import re
import socket
import tempfile
import unittest

REPO = pathlib.Path(__file__).resolve().parent.parent
PLAN = REPO / "hosts" / "unit-mac-04" / "omlx" / "bin" / "omlx_loadplan.py"
PROXY = REPO / "hosts" / "unit-mac-04" / "omlx" / "bin" / "omlx-autostart"
MODELS_JSON = REPO / "hosts" / "unit-mac-04" / "omlx" / "conf" / "models.json"
GATEWAY_TPL = REPO / "hosts" / "unit-mac-04" / "omlx" / "gateway" / "litellm-config.template.yaml"

_spec = importlib.util.spec_from_file_location("omlx_loadplan", PLAN)
lp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lp)


def load_models():
    import json
    return json.loads(MODELS_JSON.read_text(encoding="utf-8"))["models"]


class LoadPlanTests(unittest.TestCase):
    """判定逻辑(纯函数)。"""

    MODELS = {
        "coding": {"port": 8082, "size_gb": 24},
        "coding-fast": {"port": 8081, "size_gb": 35},
        "vision-large": {"port": 8183, "size_gb": 10},
        "mystery": {"port": 8099},                 # 故意不登记 size_gb
    }

    def test_allows_when_it_fits(self):
        ok, reason, detail = lp.plan_load(self.MODELS, [], "coding", lp.DEFAULT_BUDGET_GB)
        self.assertTrue(ok, reason)
        self.assertEqual(detail["want_gb"], 24)
        self.assertEqual(detail["loaded_gb"], 0.0)
        self.assertEqual(detail["after_gb"], 24.0)

    def test_counts_already_loaded_models(self):
        """已经在内存里的权重必须计入 —— 常驻集(coding+reasoning)也算。"""
        ok, reason, detail = lp.plan_load(self.MODELS, ["coding"], "vision-large", lp.DEFAULT_BUDGET_GB)
        self.assertTrue(ok, reason)
        self.assertEqual(detail["loaded_gb"], 24.0)
        self.assertEqual(detail["after_gb"], 34.0)

    def test_refuses_when_would_exceed_budget(self):
        """这就是 2026-12-05 那次 panic 要拦的动作。

        已加载 coding(24GB) 再想加载 coding-fast(35GB) = 59GB > 预算 40GB ⇒ 拒绝。
        """
        ok, reason, detail = lp.plan_load(self.MODELS, ["coding"], "coding-fast", 40)
        self.assertFalse(ok)
        self.assertIn("预算", reason)
        self.assertIn("24", reason)      # 已加载
        self.assertIn("35", reason)      # 要加的
        self.assertIn("59", reason)      # 合计
        self.assertIn("40", reason)      # 预算
        self.assertEqual(detail["after_gb"], 59.0)

    def test_refuses_unknown_key(self):
        ok, reason, _ = lp.plan_load(self.MODELS, [], "no-such-model", lp.DEFAULT_BUDGET_GB)
        self.assertFalse(ok)
        self.assertIn("未知 key", reason)

    def test_refuses_model_without_size(self):
        """体积没登记 ⇒ 拒绝盲加载(fail closed), 不能当成 0 GB 放行。"""
        ok, reason, _ = lp.plan_load(self.MODELS, [], "mystery", lp.DEFAULT_BUDGET_GB)
        self.assertFalse(ok)
        self.assertIn("size_gb", reason)

    def test_refuses_when_budget_not_configured(self):
        ok, reason, _ = lp.plan_load(self.MODELS, [], "coding", 0)
        self.assertFalse(ok)
        self.assertIn("预算未配置", reason)

    def test_loaded_gb_skips_models_without_size(self):
        """体积未登记的在内存里 ⇒ 不计入(宁可低估, 也不要虚报)。"""
        self.assertEqual(lp.loaded_gb(self.MODELS, ["mystery"]), 0.0)
        self.assertEqual(lp.loaded_gb(self.MODELS, ["coding", "mystery", "vision-large"]), 34.0)

    def test_budget_boundary_is_inclusive(self):
        """恰好等于预算 ⇒ 允许(与 80 GB 上限同口径: <= 放行)。"""
        ok, _reason, detail = lp.plan_load(self.MODELS, [], "coding-fast", 35)
        self.assertTrue(ok)
        self.assertEqual(detail["after_gb"], 35.0)


class CatalogTests(unittest.TestCase):
    """仓内真源必须提供预算计算所需的体积数据。"""

    def test_every_model_has_size_gb(self):
        models = load_models()
        missing = [k for k in models if lp.model_size_gb(models, k) is None]
        self.assertEqual(missing, [], f"这些模型没登记 size_gb, 预算算不准: {missing}")

    def test_gateway_local_backends_exceed_the_budget(self):
        """守卫必须真的咬得住 —— 网关那批本地后端的权重合计要超过预算。

        如果哪天网关只挂了一个小模型, 这条会红 ⇒ 那时守卫确实成了摆设(可以再调预算)。
        """
        text = GATEWAY_TPL.read_text(encoding="utf-8")
        keys = set(re.findall(r"api_base:\s*http://127\.0\.0\.1:9000/([A-Za-z0-9_-]+)/v1", text))
        self.assertGreaterEqual(len(keys), 4, f"网关本地后端解析不到: {text[:400]!r}")
        models = load_models()
        total = sum(lp.model_size_gb(models, k) or 0 for k in keys)
        self.assertGreater(total, lp.DEFAULT_BUDGET_GB,
                           f"网关本地后端 {sorted(keys)} 合计 {total}GB 未超过预算 "
                           f"{lp.DEFAULT_BUDGET_GB}GB —— 守卫成了摆设")


class LoadStateTests(unittest.TestCase):
    """已加载 / 正在加载 的分账 —— 观测与守卫共用同一份口径。

    为什么要分开(2026-12-06): 面板要能回答两个不同的问题 ——
      "内存被谁占着"(已加载) 与 "有多少模型正在同时加载"(并发加载风暴的前兆)。
    只给一个合计数, 这两个问题都答不了。
    """

    MODELS = {
        "coding": {"port": 0, "size_gb": 24},
        "coding-fast": {"port": 0, "size_gb": 35},
    }

    def _listening_socket(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        self.addCleanup(s.close)
        return s.getsockname()[1]

    def _closed_port(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        return port

    def test_listening_model_counts_as_loaded(self):
        port = self._listening_socket()
        models = {"coding": {"port": port, "size_gb": 24}}
        loaded, pending = lp.load_state(models, None, "127.0.0.1")
        self.assertEqual(loaded, ["coding"])
        self.assertEqual(pending, [])

    def test_loading_model_is_pending_not_loaded(self):
        """端口还没开但 pid 活着 ⇒ 正在加载, 不能算成"已加载"。"""
        with tempfile.TemporaryDirectory() as td:
            (pathlib.Path(td) / "coding.pid").write_text(str(os.getpid()), encoding="utf-8")
            models = {"coding": {"port": self._closed_port(), "size_gb": 24}}
            loaded, pending = lp.load_state(models, td, "127.0.0.1")
            self.assertEqual(loaded, [])
            self.assertEqual(pending, ["coding"])

    def test_report_counts_loading_models_in_the_weight(self):
        """正在加载的模型**也占预算** ⇒ 报告里的权重合计必须把它算进去。

        不算的话: 面板显示"只占 24GB", 守卫实际按 59GB 拒放行 ⇒ 两边说法不一致。
        """
        with tempfile.TemporaryDirectory() as td:
            (pathlib.Path(td) / "coding.pid").write_text(str(os.getpid()), encoding="utf-8")
            models = {"coding": {"port": self._closed_port(), "size_gb": 24}}
            lines = lp.report_lines(models, td, "127.0.0.1", lp.DEFAULT_BUDGET_GB)
            got = dict(line.split("=", 1) for line in lines)
            self.assertEqual(got["omlx_loading_models"], "1")
            self.assertEqual(got["omlx_loaded_models"], "0")
            self.assertEqual(got["omlx_loaded_gb"], "24")
            # ⚠ 2026-12-10 订正(台账 §0.58): 原来这里**写死 72** ⇒⇒ 预算重标定后
            #   读的人会把 72 当成"生产预算" ⇒⇒ 现在一律从模块默认值派生。
            #   用 %.0f 比对 —— 报告行就是这个格式(int/float 都不该影响)。
            self.assertEqual(got["omlx_budget_gb"], "%.0f" % lp.DEFAULT_BUDGET_GB)
            self.assertEqual(got["omlx_load_headroom_gb"],
                             "%.0f" % (lp.DEFAULT_BUDGET_GB - 24))

    def test_report_lines_are_key_equals_value(self):
        """采集面按 key=value 收 ⇒ 行格式不能变。"""
        lines = lp.report_lines({"coding": {"port": 1, "size_gb": 24}}, None, "127.0.0.1",
                                lp.DEFAULT_BUDGET_GB)
        for line in lines:
            self.assertRegex(line, r"^[a-z0-9_]+=-?[0-9.]+$", f"非法行: {line}")

    def test_cli_report_mode_prints_the_same_lines(self):
        """CLI 的 --report 与 report_lines 同源(采集面看到的 = 守卫算账时看到的)。"""
        import io as _io
        import contextlib as _ctx
        buf = _io.StringIO()
        with _ctx.redirect_stdout(buf):
            rc = lp._load_cli(["--models", str(MODELS_JSON), "--report"])
        self.assertEqual(rc, 0)
        for key in ("omlx_loaded_models", "omlx_loading_models", "omlx_loaded_gb",
                    "omlx_budget_gb", "omlx_load_headroom_gb"):
            self.assertIn(key + "=", buf.getvalue())


class ProxyContractTests(unittest.TestCase):
    """契约: 代理脚本必须真的接上守卫(否则改了逻辑也不会有测试变红)。"""

    def setUp(self):
        self.src = PROXY.read_text(encoding="utf-8")

    def test_proxy_imports_the_planner(self):
        self.assertIn("from omlx_loadplan import", self.src)
        self.assertIn("plan_load", self.src)

    def test_proxy_calls_plan_load_before_serving(self):
        """判定必须在 `omlx serve` 之前 —— 之后就来不及了。"""
        call = self.src.find("plan_load(")
        serve = self.src.find('"serve", key')
        self.assertGreater(call, 0, "代理没调用 plan_load")
        self.assertGreater(serve, 0, "代理里找不到 omlx serve 调用")
        self.assertLess(call, serve, "判定必须发生在拉起模型之前")

    def test_proxy_serializes_loads(self):
        """全局加载锁: 同时只允许一个模型在加载(per-key 锁挡不住跨 key 并发)。"""
        self.assertIn("_load_lock = threading.Lock()", self.src)
        self.assertIn("with _load_lock:", self.src)

    def test_proxy_fails_closed_when_guard_missing(self):
        """守卫文件缺失 ⇒ 拒绝加载, 不放行。"""
        self.assertIn("plan_load is None", self.src)
        self.assertIn("拒绝加载", self.src)

    def test_proxy_keeps_its_existing_contract(self):
        """别把既有行为改坏了: 片段协议 / 不用 exit / 按 key 取端口。"""
        self.assertNotIn("exit(", self.src.replace("sys.exit", ""))
        self.assertIn("touch(key)", self.src)
        self.assertIn('f"http://{HOST}:{port}/{rest}"', self.src)



class MachineCeilingTests(unittest.TestCase):
    """机侧 oMLX 内存上限的读数(2026-12-10, 台账 §0.58 / W7-F21)。

    ⚠ 为什么要有: 仓内 README / run-resident.sh / omlx-autostart 都写着
      「机侧 memory_guard_custom_ceiling_gb=80」⇒⇒ 但 2026-12-10 实测线上是
      **0.0 + tier=balanced** ⇒⇒ 2026-12-06 09:14 设过 80, **09:16 被 app 重启
      重写回默认** ⇒⇒ 四天没人知道 ⇒⇒ 机侧那道「兜底驱逐」是关着的。
    ⇒ ⇒ 所以这个值必须**被读出来、被断言、被上报**。
    """

    def _write(self, body: str) -> str:
        fd, path = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body)
        self.addCleanup(lambda: pathlib.Path(path).unlink(missing_ok=True))
        return path

    def test_reads_the_custom_ceiling(self):
        path = self._write('{"memory": {"memory_guard_custom_ceiling_gb": 80.0}}')
        self.assertEqual(lp.machine_ceiling_gb(path), 80.0)

    def test_zero_means_no_custom_ceiling_and_is_not_none(self):
        """⚠ 0.0 是**有意义的值**(没设上限 = 漂移)⇒ ⇒ 绝不能与「读不到」混成 None。"""
        path = self._write('{"memory": {"memory_guard_custom_ceiling_gb": 0.0}}')
        self.assertEqual(lp.machine_ceiling_gb(path), 0.0)

    def test_unreadable_is_none_not_zero(self):
        """⚠ 读不到 ⇒ ⇒ 不可判定 ⇒ ⇒ 绝不拿 0 冒充「没有上限」(读不到 ≠ 没有)。"""
        self.assertIsNone(lp.machine_ceiling_gb("/nonexistent/settings.json"))
        path = self._write("{ 这不是 json")
        self.assertIsNone(lp.machine_ceiling_gb(path))
        path = self._write('{"memory": {"memory_guard_custom_ceiling_gb": "很大"}}')
        self.assertIsNone(lp.machine_ceiling_gb(path))

    def test_report_emits_the_ceiling_line(self):
        path = self._write('{"memory": {"memory_guard_custom_ceiling_gb": 80.0}}')
        lines = lp.report_lines({}, None, "127.0.0.1", 42, path)
        self.assertIn("omlx_machine_ceiling_gb=80.0", lines)

    def test_report_omits_the_line_when_unreadable(self):
        """⚠ 读不到 ⇒ ⇒ 那一行**不输出** ⇒ ⇒ 采集面据此判「不可判定」而不是「漂移」。"""
        lines = lp.report_lines({}, None, "127.0.0.1", 42, "/nonexistent/settings.json")
        self.assertFalse([l for l in lines if l.startswith("omlx_machine_ceiling_gb=")],
                         "读不到就整行不输出 ⇒⇒ 不拿 0 冒充")


class BudgetRecalibrationTests(unittest.TestCase):
    """加载预算与机侧上限**同一把尺子**(2026-12-10 重标定)。"""

    def test_budget_is_derived_from_the_machine_ceiling(self):
        """⚠ 预算不许再写死 ⇒⇒ 必须由「机侧上限 - 余量」除以实测占用比换算出来。"""
        self.assertEqual(
            lp.DEFAULT_BUDGET_GB,
            round((lp.MACHINE_CEILING_GB - lp.FOOTPRINT_MARGIN_GB) / lp.OCCUPANCY_RATIO),
        )
        self.assertEqual(lp.MACHINE_CEILING_GB, 80.0)

    def test_old_budget_would_have_overrun_the_machine(self):
        """⚠ 旧预算 72(声明权重)⇒⇒ 预测总占用 122 GB ⇒⇒ 顶穿 128 GB 机器的兜底线
        ⇒⇒ 这就是必须收窄的理由(用例把这个结论钉住, 别把它改回 72)。"""
        old = 72.0
        self.assertGreater(old * lp.OCCUPANCY_RATIO, lp.MACHINE_CEILING_GB)
        self.assertLessEqual(lp.DEFAULT_BUDGET_GB * lp.OCCUPANCY_RATIO,
                             lp.MACHINE_CEILING_GB)

    def test_current_pair_still_fits(self):
        """⚠ 收窄不得把**在役组合**拒掉:coding(24) + reasoning(8) = 32 ⇒⇒ 必须仍放行。"""
        models = {"coding": {"port": 1, "size_gb": 24}, "reasoning": {"port": 2, "size_gb": 8}}
        ok, reason, _ = lp.plan_load(models, [], "coding", lp.DEFAULT_BUDGET_GB)
        self.assertTrue(ok, reason)
        ok, reason, _ = lp.plan_load(models, ["coding"], "reasoning", lp.DEFAULT_BUDGET_GB)
        self.assertTrue(ok, reason)

    def test_dangerous_pair_is_refused(self):
        """⚠ coding-fast(35) + coding(24) = 59 ⇒⇒ 预测 100 GB ⇒⇒ 必须拒(这正是
        2026-12-05 那次 panic 的形状)。"""
        models = {"coding": {"port": 1, "size_gb": 24}, "coding-fast": {"port": 2, "size_gb": 35}}
        ok, reason, _ = lp.plan_load(models, ["coding"], "coding-fast", lp.DEFAULT_BUDGET_GB)
        self.assertFalse(ok, "59 GB 声明权重 = 100 GB 实际占用 ⇒⇒ 必须拒")
        self.assertIn("预算", reason)

if __name__ == "__main__":
    unittest.main()
