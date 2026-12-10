"""litellm 网关 fallback 级联的收敛守卫。

背景(2026-12-06 计划 §0.6 F26): `:9000` 按需自启代理把**任何** `/:key/v1/...`
请求都当成"要加载这个模型"(实测 `GET /:key/v1/models` 这种探活也会走 `ensure()`
⇒ 真的把权重读进内存)。⇒ **fallback 每往本地跳一级, 就多加载一个本地模型**。

实测(2026-12-06 12:44:44): 十个本地槽位在 **2 秒内**被全部触碰 ⇒ 守卫放行 68 GB 权重
⇒ swap 90.7%–94% ⇒ 距 12-04/05 的内核 panic 只差一步。

本测试锁住的不变量:

  P1 每请求本地加载数 ≤ 1 —— 任意 model_name 的 fallback **传递闭包**里, 最多只能出现
     一个本地 oMLX 槽位(部署指向回环的 = 走按需自启代理 = 会加载权重)。
  P2 无环 —— fallback 图不能有环(旧配置里 mythos ↔ mythos-fast 互相回落)。
  P3 目标存在 —— fallback 目标必须是 `model_list` 里真实存在的 model_name
     (LiteLLM 启动时校验, 引用不存在的直接起不来)。
  P4 本地模型的**直接**回落目标必须跨节点 —— P1 的充分条件, 也让人一眼看懂配置。
  P5 回落目标不许是云端 Provider —— 单位的数据不因为一次失败就被自动送到公网。
  P6 本地部署的槽位名必须真实存在于 `conf/models.json` —— 写错 key 会静默 503。

⚠ 为什么自己写 YAML 解析而不用 PyYAML: 仓内没有 PyYAML 依赖, 而 CI 跑的是
`uv run --python 3.12 python -m unittest discover -s tests` —— 为了一个断言去引依赖
不划算。这里只解析本文件用到的那两种结构, 但**解析不出预期数量就报错**,
绝不允许"什么都没解析到 ⇒ 断言全绿"这种假绿。
"""
import json
import pathlib
import re
import unittest

REPO = pathlib.Path(__file__).resolve().parent.parent
TEMPLATE = REPO / "hosts" / "unit-mac-04" / "omlx" / "gateway" / "litellm-config.template.yaml"
MODELS_JSON = REPO / "hosts" / "unit-mac-04" / "omlx" / "conf" / "models.json"

# 本地部署 = api_base 指向回环 ⇒ 走 :9000 按需自启代理 ⇒ 会加载权重。
#   key = 路径里那一段槽位名(coding / coding-fast / ...)。
LOCAL_RE = re.compile(
    r"^http://(?:127\.0\.0\.1|localhost|0\.0\.0\.0|\[::1\])(?::\d+)?/(?P<key>[^/]+)/v1/?$")

# unit-mac-04 是 **tagged** 节点 ⇒ 受 tailnet ACL 约束。2026-12-06 实测从它出发:
#   100.93.88.38:11434 通   100.93.88.38:1234 不通   100.64.43.36:11434 通
#   100.64.43.36:1234 不通   连 :22 也不通
# ⇒ 只能到别的节点的 **11434**。配置里的回落目标若指向别的端口, 就是一条**死链**:
#   本地模型一失败, 回落会一路挂到 timeout 才报错(2026-12-06 实测: 请求 120 s 无响应)。
# ⚠ 若日后在 Tailscale 控制台放开了别的端口, 改这里 + 改配置, 别只改一边。
#   重测方法(在 unit-mac-04 上):
#     for ip in 100.93.88.38 100.64.43.36; do for p in 22 1234 11434 8000; do
#       nc -z -G 4 $ip $p && echo "$ip:$p 通"; done; done
CROSS_NODE_ALLOWED_PORTS = (11434,)


def _strip_comment(line):
    """按 YAML 规则去注释: 只有行首或空白后的 # 才是注释(值里的 # 不算)。"""
    return re.sub(r"(?:^|\s)#.*$", "", line).rstrip()


def parse_config(text):
    """→ (model_name → api_base, model_name → [fallback 目标])。

    结构变化时宁可报错, 也不要静默解析出空字典。
    """
    models, fallbacks = {}, {}
    section = None
    in_fallbacks = False
    cur = None
    model_name_lines = 0
    for raw in text.splitlines():
        line = _strip_comment(raw)
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        s = line.strip()
        if indent == 0:
            section = s.rstrip(":")
            in_fallbacks = False
            cur = None
            continue
        if section == "model_list":
            m = re.match(r"-\s+model_name:\s*(\S+)$", s)
            if m:
                cur = m.group(1)
                models[cur] = None
                model_name_lines += 1
                continue
            m = re.match(r"api_base:\s*(\S+)$", s)
            if m and cur:
                models[cur] = m.group(1)
                continue
        if section == "router_settings":
            if s == "fallbacks:":
                in_fallbacks = True
                continue
            if in_fallbacks and s.startswith("- "):
                key, _, val = s[2:].partition(":")
                val = val.strip()
                if val.startswith("[") and val.endswith("]"):
                    targets = [t.strip() for t in val[1:-1].split(",") if t.strip()]
                else:
                    targets = [val] if val else []
                fallbacks[key.strip()] = targets
    # 解析健全性: 条数对不上就是结构变了 —— 报出来, 别当成"没有 fallback"
    assert model_name_lines == len(models) and model_name_lines > 0, \
        f"model_name 解析异常: 行数={model_name_lines} 字典={len(models)}"
    missing = [k for k, v in models.items() if not v]
    assert not missing, f"这些 model_name 没解析到 api_base(模板结构变了?): {missing}"
    return models, fallbacks


def local_key(api_base):
    """本地部署返回槽位名, 跨节点/云端返回 None。"""
    m = LOCAL_RE.match(api_base or "")
    return m.group("key") if m else None


def parse_health_exclusion(text):
    """→ (标了 disable_background_health_check 的 model_name 集合, general_settings 开关是否打开)。

    同样自己解析(仓内无 PyYAML 依赖)。解析不出预期数量时由调用方报错 —— 不许假绿。
    """
    excluded, flag = set(), False
    section = None
    cur = None
    in_model_info = False
    for raw in text.splitlines():
        line = _strip_comment(raw)
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        s = line.strip()
        if indent == 0:
            section = s.rstrip(":")
            cur = None
            in_model_info = False
            continue
        if section == "model_list":
            m = re.match(r"-\s+model_name:\s*(\S+)$", s)
            if m:
                cur = m.group(1)
                in_model_info = False
                continue
            if indent <= 4:
                in_model_info = False
            if s == "model_info:":
                in_model_info = True
                continue
            if in_model_info:
                m = re.match(r"disable_background_health_check:\s*(\S+)$", s)
                if m:
                    if m.group(1).lower() == "true":
                        excluded.add(cur)
                    in_model_info = False
            continue
        if section == "general_settings":
            m = re.match(r"health_check_skip_disabled_background_models:\s*(\S+)$", s)
            if m:
                flag = m.group(1).lower() == "true"
    return excluded, flag


def closure(start, fallbacks):
    """start 的 fallback 传递闭包(不含 start 自身)。有环就抛。"""
    seen, stack = set(), list(fallbacks.get(start, []))
    while stack:
        cur = stack.pop()
        if cur == start:
            raise AssertionError(f"fallback 环: {start}")
        if cur in seen:
            continue
        seen.add(cur)
        stack.extend(fallbacks.get(cur, []))
    return seen


class FallbackConvergenceTests(unittest.TestCase):
    """网关配置的 fallback 级联收敛。"""

    @classmethod
    def setUpClass(cls):
        cls.text = TEMPLATE.read_text(encoding="utf-8")
        cls.models, cls.fallbacks = parse_config(cls.text)
        cls.slots = set(json.loads(MODELS_JSON.read_text(encoding="utf-8"))["models"])

    def test_parser_saw_the_whole_config(self):
        """解析健全性自检: 20 个 model_name、10 个本地槽位。"""
        self.assertEqual(len(self.models), 20, f"model_name 数不对: {len(self.models)}")
        local = [k for k, v in self.models.items() if local_key(v)]
        self.assertEqual(len(local), 10, f"本地槽位数不对: {local}")
        for name, base in self.models.items():
            self.assertTrue(base.startswith("http"), f"{name} 的 api_base 不像 URL: {base}")

    def test_P1_each_request_loads_at_most_one_local_model(self):
        """P1: 任意 model_name 的 fallback 传递闭包里最多一个本地槽位。"""
        bad = {}
        for name in self.models:
            reached = {local_key(self.models[t]) for t in closure(name, self.fallbacks)
                       if t in self.models and local_key(self.models[t])}
            if len(reached) > 1:
                bad[name] = sorted(reached)
        self.assertEqual(bad, {},
                         f"这些模型的 fallback 链会加载多个本地模型: {bad}")

    def test_P2_fallback_graph_has_no_cycle(self):
        """P2: 无环(旧配置 mythos ↔ mythos-fast 互备)。"""
        for name in self.fallbacks:
            with self.subTest(model=name):
                try:
                    closure(name, self.fallbacks)
                except AssertionError as exc:
                    self.fail(str(exc))

    def test_P3_fallback_targets_exist_in_model_list(self):
        """P3: 回落目标必须真实存在(LiteLLM 启动时校验, 不存在直接起不来)。"""
        missing = {}
        for name, targets in self.fallbacks.items():
            gone = [t for t in targets if t not in self.models]
            if gone:
                missing[name] = gone
        self.assertEqual(missing, {}, f"回落目标不存在: {missing}")

    def test_P4_local_models_fall_back_across_nodes_only(self):
        """P4: 本地模型的直接回落目标必须跨节点(不含云端)。"""
        bad = {}
        for name, base in self.models.items():
            if not local_key(base):
                continue
            for target in self.fallbacks.get(name, []):
                if target not in self.models:
                    continue
                if local_key(self.models[target]):
                    bad.setdefault(name, []).append(target)
        self.assertEqual(bad, {}, f"本地模型回落到本地模型(会多加载一个): {bad}")

    def test_P5_fallback_targets_are_not_cloud_providers(self):
        """P5: 不因一次失败就把单位的数据自动送到公网。"""
        cloud = {}
        for name, targets in self.fallbacks.items():
            for target in targets:
                base = self.models.get(target, "")
                if base.startswith("https://"):
                    cloud.setdefault(name, []).append(target)
        self.assertEqual(cloud, {}, f"回落目标是云端 Provider: {cloud}")

    def test_P6_local_slot_names_exist_in_models_json(self):
        """P6: api_base 里的槽位名必须真实存在(写错 ⇒ 静默 503)。"""
        unknown = {n: local_key(b) for n, b in self.models.items()
                   if local_key(b) and local_key(b) not in self.slots}
        self.assertEqual(unknown, {}, f"api_base 指向不存在的槽位: {unknown}")

    def test_P7_fallback_targets_are_reachable_from_unit_mac_04(self):
        """P7: 回落目标必须是 unit-mac-04 **真的连得上**的端口。

        ⚠ 这条是 2026-12-06 实测逼出来的: unit-mac-04 是 tagged 节点, 受 tailnet ACL 约束,
        到别的节点只能走 **:11434**; 而旧配置里的 `mid` / `fast` / `vision-lite` 全指向
        :1234 ⇒ **全是死链** —— 本地模型一失败, 回落一路挂到超时才报错。
        ⇒ 指到死链比没有回落更糟(既没兜住, 又白等一场)。
        """
        dead = {}
        for name, targets in self.fallbacks.items():
            for target in targets:
                base = self.models.get(target)
                if not base:
                    continue
                port = re.search(r":(\d+)/", base)
                if port and int(port.group(1)) not in CROSS_NODE_ALLOWED_PORTS:
                    dead.setdefault(name, []).append((target, base))
        self.assertEqual(dead, {},
                         f"回落目标在 unit-mac-04 上连不上(ACL 只放行 {CROSS_NODE_ALLOWED_PORTS}): {dead}")

    def test_every_local_model_has_a_cross_node_fallback_or_a_documented_reason(self):
        """本地模型要么有跨节点回落, 要么在模板里显式写明"故意没有"。"""
        text = self.text
        for name, base in self.models.items():
            if not local_key(base):
                continue
            targets = self.fallbacks.get(name, [])
            if targets:
                continue
            self.assertRegex(
                text, rf"(?m)^.*\b{re.escape(name)}\b.*(?:无 fallback|没有 fallback)",
                f"本地模型 {name} 没有回落目标, 模板里也没写明为什么 ⇒ "
                f"以后有人加回来会静默变成多模型加载")

    # ── P8/P9: 健康检查隔离(2026-12-06 F29)─────────────────────────────
    # ⚠ 为什么 fallback 收敛(P1)还不够: litellm 的**健康检查**会对每个 deployment
    #   发一次**测试补全**(实测: 后端日志成对出现
    #   `GET /v1/models`(代理 healthy 探针) + `POST /v1/chat/completions 503`(加载中))
    #   ⇒ 落到 :9000 的**推理**路径 ⇒ 代理 ensure() ⇒ **一次扫描把 10 个本地槽位全拉起来**。
    #   实测 2026-12-06 15:38:45: 3 秒内 touch 全部 10 个 ⇒ 4 个 10 GB 模型被加载
    #   ⇒ 峰值 72 GB(= 守卫预算上限)。P1 拦不住这条 —— 它不走 fallback。

    def _local_names(self, text):
        models, _ = parse_config(text)
        return {n for n, b in models.items() if local_key(b)}

    def test_P8_local_slots_are_excluded_from_health_checks(self):
        """P8: 每个本地按需槽位都必须标 `model_info.disable_background_health_check: true`。"""
        excluded, _ = parse_health_exclusion(self.text)
        local = self._local_names(self.text)
        self.assertEqual(len(local), 10, f"本地槽位数不对: {sorted(local)}")
        missing = sorted(local - excluded)
        self.assertEqual(missing, [],
                         f"这些本地槽位没排除出健康检查 ⇒ 一次健康检查就会把它们全拉起来: {missing}")

    def test_P9_health_check_skip_filter_is_enabled(self):
        """P9: `general_settings.health_check_skip_disabled_background_models` 必须为 true。

        ⚠ 少了这个总开关, P8 写的 per-deployment 标记**根本不会被读** ⇒ 看着配了, 其实无效。
        """
        _, flag = parse_health_exclusion(self.text)
        self.assertTrue(flag,
                        "general_settings.health_check_skip_disabled_background_models 不是 true ⇒ "
                        "per-deployment 的 disable_background_health_check 不会被生效")

    def test_P8_negative_control(self):
        """负控: 删掉任一槽位的标记 ⇒ P8 的判定必须失败(否则这组断言是假绿)。"""
        broken = self.text.replace("      disable_background_health_check: true\n", "", 1)
        excluded, _ = parse_health_exclusion(broken)
        local = self._local_names(self.text)
        self.assertNotEqual(local, local - excluded,
                            "负控没咬到东西: 删掉标记后判定仍然成立")

    def test_P9_negative_control(self):
        """负控: 把总开关改成 false ⇒ P9 的判定必须失败。"""
        broken = self.text.replace(
            "  health_check_skip_disabled_background_models: true\n",
            "  health_check_skip_disabled_background_models: false\n", 1)
        _, flag = parse_health_exclusion(broken)
        self.assertFalse(flag, "负控没咬到东西: 把开关改 false 后判定仍然成立")


if __name__ == "__main__":
    unittest.main()
