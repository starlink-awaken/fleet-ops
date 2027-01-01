"""云端 Provider 出口白名单 + 网关出网回落策略的契约(2026-12-10, 台账 §0.61)。

⚠ 为什么要有这一层(实测, 不是推断):
  · 站点 WAN 的唯一出口是 5G CPE 的蜂窝上行; 2026-12-10 实测该 CPE 的调制解调器
    **未驻网**(modeminfo: network_type=""/rsrp=0/oper_name=""、waninfo 无 ipaddr/gateway/dns)
    ⇒⇒ 站点**整机**没有出网(实测 baidu/github/api.nvidia.com 全部 http=000, exec-host-01 同样)。
  ⇒⇒ 网关三条云端路由的上游调用全部超时(站点侧实测 http=000)⇒⇒ 这三条路由是**真的暗**。
  · 但站点有一条**可用的兜底出网**: 救援代理(exec-host-01 的控制面代理)
    → HTTP 上行 → MBP 出口(实测 MBP 有 WAN, 公网 IP 43.173.115.36)⇒⇒ 云端 Provider 走这条路可通。

⚠ 为什么是**精确主机名**而且只有 2 个:
  云端 API 是**要花钱、带凭据**的面 ⇒⇒ 放行整族等于把出口交给任意 Provider
  ⇒⇒ 只放行当前三条路由真正用到的两个主机, 端口按最小只 443。

⚠ 为什么**不走直连**: 这一层的语义是「站点自己没出网时的兜底」;
  站点直连恢复后由客户端侧(run-gateway.sh 的直连探测)自动切回直连
  ⇒⇒ 代理这边保持「上行族」的既有语义, 不改路径优先级(不在 P0 期间动已验证路径)。

契约(逐条钉住):
  ① 两个云端主机在上行层被放行(443)⇒ ⇒ 三条云端路由有路可走。
  ② 端口按最小 ⇒ ⇒ 只 443, 其余(80/8443/22/8080)一律拒。
  ③ 这一层**不在直连路径**上 ⇒ ⇒ 直连只认写死的主机名, 层次职责不混。
  ④ 这一层能**单独**关掉 ⇒ ⇒ 直连路径与其它层互不继承。
  ⑤ 负控: 任何**别的** Provider(尤其代码托管面 github)都不许被放行 ⇒⇒ 不许变成开放代理。
  ⑥ 已退役的智谱原生路由(open.bigmodel.cn)**不许**借这次改动回来。
  ⑦ 网关 runner 的出网策略: **直连优先, 探测失败才回落**救援代理 ⇒⇒ 救援通道撤除后不影响云端路由。
  ⑧ runner 的 NO_PROXY 必须覆盖模板里**全部本地上游**(同站点 LAN 与 tailnet)
     ⇒⇒ 否则本地路由会被塞进代理 ⇒⇒ 代理只放行云端 Provider ⇒⇒ 它们一律 403 ⇒⇒ 本地路由反而被弄坏。
"""
import re
import sys
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

import ts_controlplane_proxy as proxy  # noqa: E402

TEMPLATE = REPO / "hosts/unit-mac-04/omlx/gateway/litellm-config.template.yaml"
RUNNER = REPO / "hosts/unit-mac-04/omlx/launchd/run-gateway.sh"

CLOUD_HOSTS = ("integrate.api.nvidia.com", "api.longcat.chat")


class CloudApiUpstreamTier(unittest.TestCase):
    """①②③④ 这一层的放行面与独立性。"""

    def test_cloud_api_hosts_are_allowed_on_the_upstream_tier(self):
        """① 两个云端主机在 443 上被放行 ⇒⇒ 三条云端路由有路可走。"""
        for host in CLOUD_HOSTS:
            with self.subTest(host=host):
                self.assertTrue(proxy.is_allowed(host, 443),
                                f"{host} 上行放行不了 ⇒⇒ 云端路由必然超时")

    def test_cloud_api_ports_stay_minimal(self):
        """② 只放 443 ⇒⇒ 其余端口一律拒(暴露面按最小)。"""
        for host in CLOUD_HOSTS:
            for port in (80, 8443, 22, 8080, 9000):
                with self.subTest(host=host, port=port):
                    self.assertFalse(proxy.is_allowed(host, port))

    def test_cloud_tier_is_not_on_the_direct_path(self):
        """③ 直连路径只认写死的主机名 ⇒⇒ 云端 Provider 一律走上行。"""
        for host in CLOUD_HOSTS:
            with self.subTest(host=host):
                self.assertFalse(
                    proxy.is_allowed(host, 443,
                                    allow_hosts=proxy.DEFAULT_DIRECT_HOSTS,
                                    allow_ports=proxy.DEFAULT_DIRECT_PORTS,
                                    allow_patterns=(),
                                    fleet_derp_hosts=(),
                                    cloud_api_hosts=()),
                )

    def test_cloud_tier_is_independently_switchable(self):
        """④ 这一层能单独关掉 ⇒⇒ 与其它层互不继承。"""
        for host in CLOUD_HOSTS:
            with self.subTest(host=host):
                self.assertFalse(
                    proxy.is_allowed(host, 443,
                                    allow_hosts=(), allow_ports=(),
                                    allow_patterns=(), allow_pattern_ports=(),
                                    fleet_derp_hosts=(), fleet_derp_ports=(),
                                    cloud_api_hosts=(), cloud_api_ports=()),
                )

    def test_other_providers_are_not_allowed(self):
        """⑤⚠ 负控: 别的 Provider 一律不放行 ⇒⇒ 不许变成开放代理。"""
        negatives = [
            "api.openai.com", "api.anthropic.com", "generativelanguage.googleapis.com",
            "api.mistral.ai", "api.deepseek.com", "api.stepfun.com",
            # ⚠ 代码托管面: 之前已明确裁决「不放 GitHub」⇒⇒ 不许借这次改动进来
            "github.com", "api.github.com", "raw.githubusercontent.com",
            # 形态攻击
            "integrate.api.nvidia.com.evil.com", "evil-integrate.api.nvidia.com",
            "api.longcat.chat.evil.com", "not-api.longcat.chat",
        ]
        for host in negatives:
            with self.subTest(host=host):
                self.assertFalse(proxy.is_allowed(host, 443),
                                 f"{host} 被放行了 ⇒⇒ 暴露面扩大了")

    def test_retired_zhipu_host_is_not_allowed(self):
        """⑥ 已退役的智谱原生路由不许借这次改动回来(它的路由已改指 NVIDIA)。"""
        self.assertNotIn("open.bigmodel.cn", proxy.DEFAULT_ALLOW_CLOUD_API_HOSTS)
        self.assertFalse(proxy.is_allowed("open.bigmodel.cn", 443))

    def test_cloud_tier_holds_only_the_two_current_providers(self):
        """⚠ 这一层的面必须**恰好**是两个主机 ⇒⇒ 多一个都是暴露面扩大。"""
        self.assertEqual(set(proxy.DEFAULT_ALLOW_CLOUD_API_HOSTS), set(CLOUD_HOSTS))
        self.assertEqual(set(proxy.DEFAULT_ALLOW_CLOUD_API_PORTS), {443})


class GatewayEgressFallbackContract(unittest.TestCase):
    """⑦⑧ 网关 runner 的出网策略契约。"""

    @classmethod
    def setUpClass(cls):
        cls.runner = RUNNER.read_text()
        cls.template = TEMPLATE.read_text()
        m = re.search(r'^GATEWAY_NO_PROXY="([^"]+)"', cls.runner, re.M)
        assert m, "runner 里必须有 GATEWAY_NO_PROXY"
        cls.no_proxy = [p.strip() for p in m.group(1).split(",") if p.strip()]

    def test_runner_prefers_direct_and_falls_back_to_rescue_proxy(self):
        """⑦ 直连优先 + 探测失败才回落 ⇒⇒ 救援通道撤除后云端路由不受影响。"""
        self.assertIn("CLOUD_PROBE_URL", self.runner, "runner 必须有直连探测")
        self.assertIn("RESCUE_PROXY_URL", self.runner, "runner 必须有救援代理兜底")
        # 探测成功 ⇒ 不导出代理变量; 探测失败 ⇒ 才导出
        probe_block = self.runner.split("if curl -s -m 6 -o /dev/null", 1)
        self.assertEqual(len(probe_block), 2, "runner 里必须有一处直连探测分支")
        else_block = probe_block[1].split("else", 1)
        self.assertEqual(len(else_block), 2, "探测分支必须有 else 兜底")
        fallback = else_block[1]
        export_lines = [ln for ln in fallback.splitlines() if ln.strip().startswith("export ")]
        self.assertTrue(export_lines, "兜底分支必须有 export")
        exported = " ".join(export_lines)
        for var in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "NO_PROXY", "no_proxy"):
            self.assertIn(var, exported, f"兜底分支必须导出 {var}")
        # ⚠ 探测成功的那一侧**不许**导出代理变量 ⇒⇒ 站点直连恢复后自动走直连。
        success_side = probe_block[1].split("else", 1)[0]
        self.assertNotIn("export HTTP_PROXY", success_side,
                         "直连可用时也导出代理 ⇒⇒ 永远绕远路, 且救援通道撤除后云端路由会跟着断")

    def test_no_proxy_covers_every_local_upstream(self):
        """⑧⚠⚥ 模板里每个**本地**上游都必须在 NO_PROXY 里。

        ⚠ 本地上游 = api_base 是 http:// 的那些(同站点 LAN 与 tailnet)
          ⇒⇒ 它们必须直连, 不能进代理 ⇒⇒ 代理只放行云端 Provider ⇒⇒ 进了就是 403。
        """
        local_bases = re.findall(r"api_base:\s*(http://[^\s]+)", self.template)
        self.assertTrue(local_bases, "模板里应当有本地 http:// 上游")
        missing = []
        for base in local_bases:
            host = base.split("//", 1)[1].split(":", 1)[0]
            if host not in self.no_proxy:
                missing.append(f"{base} (host={host})")
        self.assertEqual(missing, [],
                         f"这些本地上游没进 NO_PROXY ⇒⇒ 会被塞进救援代理 ⇒⇒ 403: {missing}")

    def test_no_proxy_keeps_loopback_and_localhost(self):
        """⚠ 回环与 localhost 必须在 NO_PROXY 里(网关自身与本地工具链都要直连)。"""
        for entry in ("localhost", "127.0.0.1"):
            self.assertIn(entry, self.no_proxy)


if __name__ == "__main__":
    unittest.main()
