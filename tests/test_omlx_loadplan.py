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
import pathlib
import re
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
        ok, reason, detail = lp.plan_load(self.MODELS, [], "coding", 72)
        self.assertTrue(ok, reason)
        self.assertEqual(detail["want_gb"], 24)
        self.assertEqual(detail["loaded_gb"], 0.0)
        self.assertEqual(detail["after_gb"], 24.0)

    def test_counts_already_loaded_models(self):
        """已经在内存里的权重必须计入 —— 常驻集(coding+reasoning)也算。"""
        ok, reason, detail = lp.plan_load(self.MODELS, ["coding"], "vision-large", 72)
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
        ok, reason, _ = lp.plan_load(self.MODELS, [], "no-such-model", 72)
        self.assertFalse(ok)
        self.assertIn("未知 key", reason)

    def test_refuses_model_without_size(self):
        """体积没登记 ⇒ 拒绝盲加载(fail closed), 不能当成 0 GB 放行。"""
        ok, reason, _ = lp.plan_load(self.MODELS, [], "mystery", 72)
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


if __name__ == "__main__":
    unittest.main()
