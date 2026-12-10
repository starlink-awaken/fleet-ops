"""litellm 网关**路由自身失效**的修复守卫(2026-12-10, 台账 §0.60 / W7-nvidia-glm)。

⚠ 要钉住的是什么(实测, 不是推断):
  · `nvidia` 路由 = NVIDIA NIM 的 `deepseek-ai/deepseek-v4-flash-0731`
    ⇒⇒ 上游 **410 Gone**(`The model ... has reached its end of life on 2026-09-21`)。
  · `glm` 路由 = 智谱 `glm-4.7-flash` ⇒⇒ 上游 **401 身份验证失败**。
    ⇒⇒ 归因到**源头**: 机-local 密钥文件里的 ZHIPU_API_KEY 是 `id(32 hex) + secret(仅 16 位)`
      ⇒⇒ secret 被截断 ⇒⇒ 机-local 与卷上渲染值**同一份指纹** ⇒⇒ 机器侧没有完整 key 可复原
      ⇒⇒ 机器侧无法自救 ⇒⇒ 改指 NVIDIA 上的 `z-ai/glm-5.3-flash`(同一把**可用** key, 实测 200)。
  ⇒⇒ 两条都曾是**硬错**(不是超时)⇒⇒ 白白占着健康检查的失败位。

⚠ 另外钉住「三条中枢路由改指单位 LAN」:
  · 原来指 `100.93.88.38:1234`(tailnet)⇒⇒ 但 tailnet ACL 的舰队组规则里**没有 1234**
    ⇒⇒ 再叠上「unit-mac-04 自己的 tailscaled 在断网事故后没有数据面」
    ⇒⇒ 这三条路由整片是黑的(实测 :1234 走 tailnet 0/10)。
  · 而 unit-mac-04 与 unit-mac-03 **同处单位站** ⇒⇒ 走 LAN 才是该走的路
    (中枢的 LM Studio 实测监听 *:1234 ⇒⇒ unit-mac-04 实测 http=200 / 10 ms)。

本测试**不碰网络、不碰真机**, 只读仓内模板; 断言的是**配置事实**, 不是「这台机器恰好装了什么」。
"""
import pathlib
import re
import unittest

REPO = pathlib.Path(__file__).resolve().parent.parent
TEMPLATE = REPO / "hosts" / "unit-mac-04" / "omlx" / "gateway" / "litellm-config.template.yaml"

# 中枢在单位 LAN 上的地址(与 tools/collect.py 里 BOT01_SOURCE 同一个 192.168.77.203)。
HUB_LAN_BASE = "http://192.168.77.203:1234/v1"
HUB_TAILNET_BASE = "http://100.93.88.38:1234/v1"

# 三条走中枢 LM Studio 的路由(改指 LAN 的那三条)。
HUB_SERVED_ROUTES = ("mini-chat", "ocr", "vision-lite")

# 两条走中枢 Ollama 的路由: **不改** —— 中枢的 ollama 只绑它自己的 Tailscale 地址
# (实测 192.168.77.203:11434 CLOSED)⇒⇒ LAN 走不通 ⇒⇒ 只能等 unit-mac-04 的 tailnet 恢复。
OLLAMA_ROUTES = ("mini-9b", "embed-bge")

# 已经 EOL 的模型名(上游 410)⇒⇒ 不许再出现在模板里。
EOL_MODEL_NAMES = (
    "deepseek-ai/deepseek-v4-flash-0731",
    "deepseek-ai/deepseek-v4-flash",
)


def _entries(text):
    """model_name → 那一段的原文(按 `- model_name: X` 切块)。"""
    blocks = {}
    matches = list(re.finditer(r"^  - model_name: (\S+)\s*$", text, re.M))
    for idx, m in enumerate(matches):
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        blocks[m.group(1)] = text[m.start():end]
    return blocks


def _field(block, key):
    m = re.search(rf"^\s+{re.escape(key)}:\s*(\S+)\s*$", block, re.M)
    return m.group(1) if m else None


class GatewayRouteRepairTests(unittest.TestCase):
    """§0.60 的两条云端路由 + 三条中枢路由。"""

    @classmethod
    def setUpClass(cls):
        cls.text = TEMPLATE.read_text(encoding="utf-8")
        cls.blocks = _entries(cls.text)

    # ── 云端两条 ────────────────────────────────────────────────────────
    def test_nvidia_route_points_at_a_live_model(self):
        """⚠ nvidia 路由不许再指已 EOL 的 deepseek-v4-flash ⇒⇒ 换活的模型。"""
        block = self.blocks.get("nvidia")
        self.assertIsNotNone(block, "模板里没有 nvidia 路由")
        model = _field(block, "model")
        for eol in EOL_MODEL_NAMES:
            self.assertNotIn(eol, model,
                             f"nvidia 路由还指着已 EOL 的 {eol}(上游 410 Gone)")
        self.assertEqual(_field(block, "api_base"), "https://integrate.api.nvidia.com/v1",
                         "nvidia 路由的 api_base 变了 ⇒⇒ 换供应商要重新评估凭据与成本")
        self.assertEqual(_field(block, "api_key"), "${NVIDIA_API_KEY}",
                         "nvidia 路由的 key 占位符变了 ⇒⇒ 渲染会中止")

    def test_glm_route_is_served_by_the_working_nvidia_key(self):
        """⚠ glm 路由改指 NVIDIA 上的 GLM ⇒⇒ model_name 与能力都保住, 且不需要新凭据。"""
        block = self.blocks.get("glm")
        self.assertIsNotNone(block, "模板里没有 glm 路由")
        self.assertEqual(_field(block, "model"), "openai/z-ai/glm-5.3-flash",
                         "glm 路由的上游模型变了 ⇒⇒ 「glm 这个 model_name」的能力口径要重新评估")
        self.assertEqual(_field(block, "api_base"), "https://integrate.api.nvidia.com/v1",
                         "glm 路由的 api_base 不是 NVIDIA ⇒⇒ 智谱那一支的 key 是截断的(401)")
        self.assertEqual(_field(block, "api_key"), "${NVIDIA_API_KEY}",
                         "glm 路由的 key 占位符变了 ⇒⇒ 渲染会中止")

    def test_zhipu_provider_is_fully_retired(self):
        """⚠ 智谱那一支**整个退役** ⇒⇒ 路由定义里不许再出现它的变量名或域名。

        ⚠ 为什么变量名必须**连注释里都没有**: 渲染脚本是对**整份文本**做
          `re.sub(r"\\$\\{([A-Z0-9_]+)\\}", ...)` 的 ⇒⇒ 注释里留一个占位符
          ⇒⇒ 下发出来的配置里会把**真 key 填进注释** ⇒⇒ 密钥泄漏。
        ⚠ 而域名可以出现在**恢复指引**的注释里(那是给人看的操作说明)⇒⇒
          这条断言只查路由定义的 api_base。
        """
        self.assertNotIn("${ZHIPU_API_KEY}", self.text,
                         "模板里还有 ZHIPU_API_KEY ⇒⇒ 智谱那一支没退役干净"
                         "(⚠ 连注释里都不能留: 渲染会把真 key 填进去)")
        for name, block in self.blocks.items():
            with self.subTest(route=name):
                self.assertNotIn("open.bigmodel.cn", _field(block, "api_base") or "",
                                 f"{name} 路由还指着智谱 ⇒⇒ 那把 key 是截断的(401)")

    def test_longcat_route_is_untouched(self):
        """⚠ longcat 那条是**活的**(2026-12-10 实测 http=200)⇒⇒ 不许被顺手改掉。"""
        block = self.blocks.get("longcat")
        self.assertIsNotNone(block, "模板里没有 longcat 路由")
        self.assertEqual(_field(block, "model"), "openai/LongCat-2.0")
        self.assertEqual(_field(block, "api_base"), "https://api.longcat.chat/openai")

    # ── 中枢三条 ────────────────────────────────────────────────────────
    def test_hub_served_routes_point_at_the_unit_lan(self):
        """⚠ 三条中枢路由改指单位 LAN ⇒⇒ 免 root 就能恢复(04 的 tailnet 仍黑)。"""
        for name in HUB_SERVED_ROUTES:
            with self.subTest(route=name):
                block = self.blocks.get(name)
                self.assertIsNotNone(block, f"模板里没有 {name} 路由")
                self.assertEqual(_field(block, "api_base"), HUB_LAN_BASE,
                                 f"{name} 的 api_base 不是单位 LAN ⇒⇒ tailnet ACL 缺口会继续挡它")

    def test_no_hub_served_route_still_points_at_the_blocked_tailnet_port(self):
        """⚠ 反过来钉住: 这三条**不许**再指 tailnet 的 :1234(ACL 缺口, 实测 0/10)。"""
        for name in HUB_SERVED_ROUTES:
            with self.subTest(route=name):
                block = self.blocks.get(name)
                self.assertNotIn(HUB_TAILNET_BASE, block,
                                 f"{name} 还指着被 ACL 挡的 tailnet :1234")

    def test_ollama_routes_keep_the_tailnet_address(self):
        """⚠ 中枢的 ollama 只绑它自己的 Tailscale 地址 ⇒⇒ 这两条**不许**改指 LAN。

        ⚠ 理由(实测): 192.168.77.203:11434 CLOSED ⇒⇒ LAN 走不通 ⇒⇒ 改指 LAN 只会把
          「被 ACL 挡住」换成「连接被拒」⇒⇒ 等 unit-mac-04 的 tailnet 恢复才是正解。
        """
        for name in OLLAMA_ROUTES:
            with self.subTest(route=name):
                block = self.blocks.get(name)
                self.assertIsNotNone(block, f"模板里没有 {name} 路由")
                self.assertEqual(_field(block, "api_base"), "http://100.93.88.38:11434/v1",
                                 f"{name} 的 api_base 变了 ⇒⇒ 中枢的 ollama 不监听 LAN 地址")

    # ── 负控: 改坏必须变红 ─────────────────────────────────────────────
    def test_negative_control_reintroducing_eol_model_is_caught(self):
        """负控: 把 EOL 模型名塞回去 ⇒⇒ 上面那条判定必须失败。"""
        broken = self.text.replace(
            "      model: openai/minimaxai/minimax-m3.1-flash\n",
            "      model: openai/deepseek-ai/deepseek-v4-flash-0731\n", 1)
        self.assertNotEqual(broken, self.text, "负控没咬到东西: 模板里没有这一行")
        model = _field(_entries(broken)["nvidia"], "model")
        self.assertIn("deepseek-ai/deepseek-v4-flash-0731", model,
                      "负控没咬到东西: EOL 模型名塞回去了却没被抓住")

    def test_negative_control_pointing_back_to_tailnet_is_caught(self):
        """负控: 把中枢三条改回 tailnet 地址 ⇒⇒ 判定必须失败。"""
        broken = self.text.replace(HUB_LAN_BASE, HUB_TAILNET_BASE)
        self.assertNotEqual(broken, self.text, "负控没咬到东西: 模板里没有 LAN 地址")
        block = _entries(broken)["ocr"]
        self.assertEqual(_field(block, "api_base"), HUB_TAILNET_BASE,
                         "负控没咬到东西: 改回 tailnet 后判定仍然成立")


if __name__ == "__main__":
    unittest.main()
