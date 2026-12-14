"""litellm 网关**健康检查超时与探测模式**的收敛守卫。

背景(2026-12-06 真机实测, 从 unit-mac-04 出发):
  litellm 健康检查的默认超时是 `HEALTH_CHECK_TIMEOUT_SECONDS=60`(`litellm/constants.py`),
  且支持**按模型**覆盖(`litellm/proxy/health_check.py:200` → `model_info.health_check_timeout`)。
  实测 20 条路由里有 10 条会被探测(其余 10 条本地按需槽位已排除, 见 F29), 其中 5 条指向 **:1234**:
    100.93.88.38:1234  不通(tailnet ACL 不放行 :1234; 10 s 内 http=000)
        → mini-chat / ocr / vision-lite 探测超时 60 s
    100.64.43.36:1234  不通(同上)
        → fast / mid          探测超时 60 s
    100.93.88.38:11434 通(200 / 13 ms)
        → mini-9b / embed-bge
  ⇒ 一次 `GET /health` 被 5 条死链各挂 60 s ⇒ 整个健康检查端点被拖成 60 s。
  ⇒ 收敛动作: 给**能被探测的**(非本地)路由各加 `health_check_timeout: 10`。

  `embed-bge` 另有一处独立缺陷: 它指向 Ollama 的 `bge-m3`(**只支持 embeddings**),
  而 litellm 默认按 **chat** 模式探测 ⇒ 必然 400 `"bge-m3:latest" does not support chat`。
  ⇒ litellm 支持用 `model_info.mode` 指定探测模式
    (`litellm/proxy/health_check.py::_resolve_health_check_mode`), 故显式标 `mode: embedding`。

本测试锁住:
  T1 非本地路由**都有** `health_check_timeout: 10`(默认 60 s ⇒ 一次扫描白等一场)
  T2 本地按需槽位**都没有** `health_check_timeout`, 且**都有** `disable_background_health_check: true`
     —— 「能被探测的才有超时」这条界线不能被糊掉
  T3 `embed-bge` 标 `mode: embedding`(否则每次探测必然 400)
  T4 `general_settings` 两个开关保持原样(后台健康检查关 + 跳过已禁用的 deployment)
  T5 模板仍可解析、`model_list` 恰好 20 条(改模板时手抖改坏路由数要能被发现)
  T6 本地槽位集合与预期名单完全一致(不多不少)
  T7 负控: 改坏任一条 ⇒ 本组断言必须变红(否则这组断言是假绿)
  T8 渲染契约: 模板里的占位符必须是渲染脚本认识的三个变量(少一个 ⇒ 渲染直接中止)

⚠ 为什么自己写 YAML 解析而不用 PyYAML: 仓内**没有** PyYAML 依赖, 而 CI 跑的是
  `uv run --python 3.12 python -m unittest discover -s tests` —— 没有任何装依赖的步骤。
  ⇒ 与 `tests/test_omlx_gateway_fallbacks.py` 同一手法: 自己解析本模板用到的 YAML 子集,
    但**解析不出预期数量就报错**, 绝不允许「什么都没解析到 ⇒ 断言全绿」这种假绿。
  ⇒ 若运行环境恰好装了 PyYAML, `test_template_is_valid_yaml_for_pyyaml` 会做一次真·YAML 交叉校验;
    没装则该用例**显式 skip**(不假装通过)。

本测试不碰网络、不碰真机, 只读仓内模板文件。
"""
import pathlib
import re
import unittest

try:  # 可选: 装了 PyYAML 就做一次真·YAML 交叉校验, 没装则显式 skip
    import yaml
except ImportError:  # pragma: no cover - 取决于运行环境
    yaml = None

REPO = pathlib.Path(__file__).resolve().parent.parent
TEMPLATE = REPO / "hosts" / "unit-mac-04" / "omlx" / "gateway" / "litellm-config.template.yaml"

# 健康检查超时(秒)。10 = 跨节点可达的 :11434 实测 200 只要 13 ms ⇒ 余量绰绰有余;
# 对「被 tailnet ACL 挡」的 :1234 ⇒ 10 s 足够判定不通, 又把默认 60 s 砍到 1/6。
HEALTH_CHECK_TIMEOUT = 10

# 本地部署 = api_base 指向回环 ⇒ 走 :9000 按需自启代理 ⇒ 会被健康检查拉起权重 ⇒ 必须排除。
LOCAL_BASE_RE = re.compile(r"^http://(?:127\.0\.0\.1|localhost|0\.0\.0\.0|\[::1\])(?::\d+)?/")

# 预期名单(2026-12-06 真机实测的 20 条路由)。名单写死 ⇒ 有人增删路由时测试必须跟着改。
EXPECTED_LOCAL = (
    "coder", "coder-fast", "coder-next", "reasoner", "reasoner-lite",
    "vision", "vision-large", "mythos", "mythos-fast", "embed",
)
EXPECTED_REMOTE = (
    "mini-chat", "ocr", "vision-lite", "fast", "mid",
    "mini-9b", "embed-bge", "nvidia", "glm", "longcat",
)

# 渲染脚本(scripts/sync_omlx_volume.sh --render-gateway)的占位符正则与变量名。
# ⚠⚠ 2026-12-10: ZHIPU_API_KEY **不再**出现在模板里 —— 智谱那一支的 key 在源头就是截断的
#   (id 32 hex + secret 只 16 位, 实测 401)⇒⇒ 机器侧不可复原 ⇒⇒ glm 路由改指 NVIDIA 上的
#   z-ai/glm-5.3-flash(台账 §0.60)⇒⇒ 模板里不再引用这个变量(少一个 ⇒ 渲染少一个依赖)。
PLACEHOLDER_RE = re.compile(r"\$\{([A-Z0-9_]+)\}")
EXPECTED_PLACEHOLDERS = {"NVIDIA_API_KEY", "LONGCAT_API_KEY"}


# ── YAML 子集解析(仓内无 PyYAML 依赖)──────────────────────────────────────
def _strip_comment(line):
    """按 YAML 规则去注释: 只有行首或空白后的 # 才是注释(值里的 # 不算)。"""
    return re.sub(r"(?:^|\s)#.*$", "", line).rstrip()


def _scalar(text):
    """标量 → Python 值(bool / int / float / None / str; 行内 [a, b] → list)。"""
    text = text.strip()
    if text.startswith("[") and text.endswith("]"):
        return [_scalar(part) for part in text[1:-1].split(",") if part.strip()]
    low = text.lower()
    if low in ("true", "yes"):
        return True
    if low in ("false", "no"):
        return False
    if low in ("null", "~", ""):
        return None
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if re.fullmatch(r"-?\d+\.\d+", text):
        return float(text)
    return text


def _tokenize(text):
    """→ [(indent, 内容, 行号)]; 空行与注释行丢弃, 制表符直接报错(YAML 不允许)。"""
    tokens = []
    for lineno, raw in enumerate(text.splitlines(), 1):
        if "\t" in raw:
            raise AssertionError(f"第 {lineno} 行含制表符(YAML 不允许): {raw!r}")
        line = _strip_comment(raw)
        if not line.strip():
            continue
        tokens.append((len(line) - len(line.lstrip()), line.strip(), lineno))
    return tokens


def _split_key(content, lineno):
    """'key: value' / 'key:' → (key, value|None)。不像 key: value 就报错。"""
    key, sep, rest = content.partition(":")
    if not sep or not key.strip() or " " in key.strip():
        raise AssertionError(f"第 {lineno} 行不是 'key: value' 形态: {content!r}")
    return key.strip(), rest.strip()


def _parse_mapping(tokens, i, indent):
    """解析一个映射块 → (dict, 下一个 token 下标)。"""
    result = {}
    while i < len(tokens):
        ind, content, lineno = tokens[i]
        if ind < indent:
            break
        if ind > indent:
            raise AssertionError(f"第 {lineno} 行缩进异常(期望 {indent} 空格): {content!r}")
        if content.startswith("- "):
            break
        key, rest = _split_key(content, lineno)
        if rest:
            result[key] = _scalar(rest)
            i += 1
            continue
        if i + 1 < len(tokens) and tokens[i + 1][0] > indent:
            value, i = _parse_block(tokens, i + 1, tokens[i + 1][0])
            result[key] = value
        else:
            result[key] = None
            i += 1
    return result, i


def _parse_sequence(tokens, i, indent):
    """解析一个序列块 → (list, 下一个 token 下标)。"""
    items = []
    while i < len(tokens):
        ind, content, lineno = tokens[i]
        if ind < indent:
            break
        if ind > indent:
            raise AssertionError(f"第 {lineno} 行缩进异常(期望 {indent} 空格): {content!r}")
        if not content.startswith("- "):
            break
        body = content[2:].strip()
        j = i + 1
        sub = [(indent + 2, body, lineno)]
        while j < len(tokens) and tokens[j][0] > indent:
            sub.append(tokens[j])
            j += 1
        if ":" in body:
            value, _ = _parse_mapping(sub, 0, indent + 2)
        else:
            value = _scalar(body)
        items.append(value)
        i = j
    return items, i


def _parse_block(tokens, i, indent):
    return (_parse_sequence if tokens[i][1].startswith("- ") else _parse_mapping)(tokens, i, indent)


def parse_template(text):
    """解析本模板用到的 YAML 子集 → dict。结构不认识就报错(宁可报错, 不要假绿)。"""
    tokens = _tokenize(text)
    if not tokens:
        raise AssertionError("模板是空的")
    doc, i = _parse_block(tokens, 0, tokens[0][0])
    if i != len(tokens):
        raise AssertionError(f"模板尾部没解析完(第 {tokens[i][2]} 行): {tokens[i][1]!r}")
    return doc


def load_doc(text):
    """解析前先把 ${...} 换成 dummy 值 —— 与渲染脚本同样的占位符形状。"""
    return parse_template(PLACEHOLDER_RE.sub("dummy", text))


# ── 判定辅助(负控复用同一套逻辑)──────────────────────────────────────────
def _entries(doc):
    """model_name → 条目字典。"""
    out = {}
    for item in doc["model_list"]:
        out[item["model_name"]] = item
    return out


def _api_base(entry):
    return (entry.get("litellm_params") or {}).get("api_base") or ""


def _model_info(entry):
    return entry.get("model_info") or {}


def _is_local(entry):
    return bool(LOCAL_BASE_RE.match(_api_base(entry)))


def remote_without_timeout(doc):
    """非本地路由里, 缺 health_check_timeout 或值不对的。"""
    bad = []
    for name, entry in _entries(doc).items():
        if _is_local(entry):
            continue
        timeout = _model_info(entry).get("health_check_timeout")
        if timeout != HEALTH_CHECK_TIMEOUT:
            bad.append(f"{name}: health_check_timeout={timeout!r}")
    return bad


def local_with_timeout(doc):
    """本地槽位里, 误加了 health_check_timeout 的。"""
    bad = []
    for name, entry in _entries(doc).items():
        if not _is_local(entry):
            continue
        if "health_check_timeout" in _model_info(entry):
            bad.append(name)
    return bad


def local_without_exclusion(doc):
    """本地槽位里, 缺 disable_background_health_check: true 的。"""
    bad = []
    for name, entry in _entries(doc).items():
        if not _is_local(entry):
            continue
        if _model_info(entry).get("disable_background_health_check") is not True:
            bad.append(name)
    return bad


def general_settings_problems(doc):
    """general_settings 两个开关跑偏的。"""
    gs = doc.get("general_settings") or {}
    problems = []
    if gs.get("background_health_checks") is not False:
        problems.append(f"background_health_checks={gs.get('background_health_checks')!r}(应为 False)")
    if gs.get("health_check_skip_disabled_background_models") is not True:
        problems.append(
            "health_check_skip_disabled_background_models="
            f"{gs.get('health_check_skip_disabled_background_models')!r}(应为 True)")
    return problems


def _insert_into_model_info(text, model_name, line):
    """在某个条目的 model_info 段里插一行(负控用)。"""
    lines = text.splitlines(keepends=True)
    start = None
    for idx, raw in enumerate(lines):
        if raw.strip() == f"- model_name: {model_name}":
            start = idx
            break
    if start is None:
        raise AssertionError(f"模板里没有 {model_name}")
    for idx in range(start + 1, len(lines)):
        if lines[idx].rstrip() == "    model_info:":
            lines.insert(idx + 1, line)
            return "".join(lines)
    raise AssertionError(f"{model_name} 没有 model_info 段")


class GatewayHealthTimeoutTests(unittest.TestCase):
    """网关健康检查的超时 / 探测模式 / 开关收敛。"""

    @classmethod
    def setUpClass(cls):
        cls.text = TEMPLATE.read_text(encoding="utf-8")
        cls.doc = load_doc(cls.text)

    # ── T5 模板结构 ────────────────────────────────────────────────────
    def test_T5_template_parses_and_has_exactly_20_routes(self):
        """T5: 模板可解析、model_list 恰好 20 条、名字不重复。"""
        self.assertIsInstance(self.doc, dict, "模板没解析成字典 ⇒ 解析器坏了")
        self.assertEqual(
            sorted(self.doc.keys()),
            ["general_settings", "litellm_settings", "model_list", "router_settings"],
            f"顶层结构变了: {sorted(self.doc.keys())}")
        model_list = self.doc["model_list"]
        self.assertIsInstance(model_list, list, "model_list 不是列表")
        self.assertEqual(len(model_list), 20, f"路由数不是 20: {len(model_list)}")
        names = [item["model_name"] for item in model_list]
        self.assertEqual(len(set(names)), 20, f"model_name 有重复: {names}")
        for item in model_list:
            params = item.get("litellm_params") or {}
            for key in ("model", "api_base", "api_key"):
                self.assertIn(key, params, f"{item.get('model_name')} 缺 litellm_params.{key}")
            self.assertTrue(str(params["api_base"]).startswith("http"),
                            f"{item['model_name']} 的 api_base 不像 URL: {params['api_base']}")

    # ── T6 本地槽位名单 ────────────────────────────────────────────────
    def test_T6_local_slot_set_matches_expected_exactly(self):
        """T6: 本地槽位集合 = 预期名单(不多不少)。"""
        local = {name for name, entry in _entries(self.doc).items() if _is_local(entry)}
        self.assertEqual(local, set(EXPECTED_LOCAL),
                         f"本地槽位集合变了: 多={sorted(local - set(EXPECTED_LOCAL))} "
                         f"少={sorted(set(EXPECTED_LOCAL) - local)}")
        remote = {name for name, entry in _entries(self.doc).items() if not _is_local(entry)}
        self.assertEqual(remote, set(EXPECTED_REMOTE),
                         f"非本地路由集合变了: 多={sorted(remote - set(EXPECTED_REMOTE))} "
                         f"少={sorted(set(EXPECTED_REMOTE) - remote)}")

    # ── T1 非本地路由都有 10 s 超时 ───────────────────────────────────
    def test_T1_remote_routes_all_have_10s_health_check_timeout(self):
        """T1: 10 条非本地路由**都有** health_check_timeout: 10。

        ⚠ 默认是 60 s(`HEALTH_CHECK_TIMEOUT_SECONDS`): :1234 被 tailnet ACL 挡时
          一次 GET /health 会被 5 条死链各挂 60 s ⇒ 必须逐模型压到 10 s。
        """
        self.assertEqual(remote_without_timeout(self.doc), [],
                         "这些非本地路由没有 10 s 健康检查超时(会被默认 60 s 拖住): "
                         f"{remote_without_timeout(self.doc)}")

    # ── T2 本地槽位既不超时也必须被排除 ────────────────────────────────
    def test_T2_local_slots_have_no_timeout_but_are_excluded(self):
        """T2: 本地按需槽位**没有** health_check_timeout, 且**都有** 排除标记。"""
        self.assertEqual(local_with_timeout(self.doc), [],
                         "本地槽位不该有健康检查超时(它们根本不会被探测): "
                         f"{local_with_timeout(self.doc)}")
        self.assertEqual(local_without_exclusion(self.doc), [],
                         "本地按需槽位缺 disable_background_health_check: true ⇒ "
                         f"一次健康检查就会把它们全拉起来: {local_without_exclusion(self.doc)}")

    # ── T3 embed-bge 的探测模式 ───────────────────────────────────────
    def test_T3_embed_bge_uses_embedding_mode(self):
        """T3: embed-bge 必须标 mode: embedding。

        ⚠ bge-m3 只支持 embeddings; litellm 默认按 **chat** 模式探测
          ⇒ 实测必然 400 `"bge-m3:latest" does not support chat`。
        """
        entry = _entries(self.doc).get("embed-bge")
        self.assertIsNotNone(entry, "模板里没有 embed-bge")
        self.assertEqual(_model_info(entry).get("mode"), "embedding",
                         "embed-bge 缺 model_info.mode: embedding ⇒ 探测仍按 chat 模式 ⇒ 必然 400")

    # ── T4 general_settings 两个开关 ─────────────────────────────────
    def test_T4_general_settings_unchanged(self):
        """T4: 后台健康检查保持关闭 + 跳过已禁用 deployment 的过滤保持打开。"""
        self.assertEqual(general_settings_problems(self.doc), [],
                         f"general_settings 跑偏了: {general_settings_problems(self.doc)}")

    # ── T8 渲染契约 ───────────────────────────────────────────────────
    def test_T8_placeholders_match_renderer_contract(self):
        """T8: 占位符只能是渲染脚本认识的那两个变量。

        ⚠ 渲染脚本遇到缺失变量会**直接中止**(退出码非 0)⇒ 模板里多一个占位符就下发失败。
        ⚠ 2026-12-10 起是**两个**(不再是三个): 智谱那一支已退役, 见 EXPECTED_PLACEHOLDERS 上方。
        """
        found = set(PLACEHOLDER_RE.findall(self.text))
        self.assertEqual(found, EXPECTED_PLACEHOLDERS,
                         f"占位符变量名变了(渲染会中止): {sorted(found)}")

    # ── T7 负控: 改坏必须变红 ─────────────────────────────────────────
    def test_T7_negative_control_missing_timeout(self):
        """负控: 删掉一条 timeout ⇒ T1 的判定必须失败。"""
        broken = self.text.replace("      health_check_timeout: 10\n", "", 1)
        self.assertNotEqual(broken, self.text, "负控没咬到东西: 模板里没有这一行")
        self.assertNotEqual(remote_without_timeout(load_doc(broken)), [],
                            "负控没咬到东西: 删掉 timeout 后判定仍然成立")

    def test_T7_negative_control_timeout_on_local_slot(self):
        """负控: 给本地槽位加 timeout ⇒ T2 的判定必须失败。"""
        broken = _insert_into_model_info(
            self.text, "coder", "      health_check_timeout: 10\n")
        self.assertNotEqual(local_with_timeout(load_doc(broken)), [],
                            "负控没咬到东西: 给本地槽位加 timeout 后判定仍然成立")

    def test_T7_negative_control_missing_exclusion(self):
        """负控: 删掉一条排除标记 ⇒ T2 的判定必须失败。"""
        broken = self.text.replace("      disable_background_health_check: true\n", "", 1)
        self.assertNotEqual(broken, self.text, "负控没咬到东西: 模板里没有这一行")
        self.assertNotEqual(local_without_exclusion(load_doc(broken)), [],
                            "负控没咬到东西: 删掉排除标记后判定仍然成立")

    def test_T7_negative_control_wrong_timeout_value(self):
        """负控: 把 10 s 改成 30 s ⇒ T1 的判定必须失败(不能只认「有」不认「值对不对」)。"""
        broken = self.text.replace("      health_check_timeout: 10\n",
                                   "      health_check_timeout: 30\n", 1)
        self.assertNotEqual(remote_without_timeout(load_doc(broken)), [],
                            "负控没咬到东西: 改超时值后判定仍然成立")

    def test_T7_negative_control_embedding_mode_removed(self):
        """负控: 删掉 mode: embedding ⇒ T3 的判定必须失败。"""
        broken = self.text.replace("      mode: embedding\n", "", 1)
        self.assertNotEqual(broken, self.text, "负控没咬到东西: 模板里没有这一行")
        entry = _entries(load_doc(broken)).get("embed-bge")
        self.assertNotEqual(_model_info(entry).get("mode"), "embedding",
                            "负控没咬到东西: 删掉 mode 后判定仍然成立")

    def test_T7_negative_control_background_health_checks_flipped(self):
        """负控: 把后台健康检查打开 ⇒ T4 的判定必须失败。"""
        broken = self.text.replace("  background_health_checks: false\n",
                                   "  background_health_checks: true\n", 1)
        self.assertNotEqual(broken, self.text, "负控没咬到东西: 模板里没有这一行")
        self.assertNotEqual(general_settings_problems(load_doc(broken)), [],
                            "负控没咬到东西: 打开后台健康检查后判定仍然成立")

    # ── 真·YAML 交叉校验(装了 PyYAML 才跑)─────────────────────────────
    @unittest.skipIf(yaml is None, "本环境没有 PyYAML(仓内不依赖它)⇒ 跳过交叉校验")
    def test_template_is_valid_yaml_for_pyyaml(self):
        """交叉校验: 占位符替换后, 模板是合法的 YAML, 且 PyYAML 与本文件解析器结论一致。"""
        rendered = PLACEHOLDER_RE.sub("dummy", self.text)
        doc = yaml.safe_load(rendered)
        self.assertIsInstance(doc, dict)
        self.assertEqual(len(doc["model_list"]), 20)
        names = [item["model_name"] for item in doc["model_list"]]
        self.assertEqual(set(names), set(EXPECTED_LOCAL) | set(EXPECTED_REMOTE))
        by_name = {item["model_name"]: item for item in doc["model_list"]}
        for name in EXPECTED_REMOTE:
            self.assertEqual(by_name[name].get("model_info", {}).get("health_check_timeout"), 10,
                             f"{name} 在 PyYAML 里没有 health_check_timeout: 10")
        for name in EXPECTED_LOCAL:
            info = by_name[name].get("model_info", {})
            self.assertNotIn("health_check_timeout", info, f"{name} 在 PyYAML 里不该有超时")
            self.assertIs(info.get("disable_background_health_check"), True, f"{name} 缺排除标记")
        self.assertEqual(by_name["embed-bge"]["model_info"].get("mode"), "embedding")


if __name__ == "__main__":
    unittest.main()
