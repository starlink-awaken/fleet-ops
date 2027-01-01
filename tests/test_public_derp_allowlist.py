"""公共 DERP 主机名族的放行契约(2026-12-10, 台账 §0.55 / B1)。

⚠ 为什么要放行(实测, 不是推断):
  · 中枢的**生效** derp-map 有 **29 个 region** = 27 个公共(1~28, 缺 24) + 我们的 900/901
    ⇒ ⇒ 自定义 derpMap 是**追加**而非替换 ⇒ ⇒ 客户端**会**去连公共 DERP。
  · 而 exec-host-01 的代理白名单当时只有「控制面 4 域名 + 自建 DERP」⇒ ⇒ 公共 DERP **一律 403**
    ⇒ ⇒ 实测(2026-12-10 中枢侧): derp20c.tailscale.com → `CONNECT tunnel failed, response 403`
    ⇒ ⇒ 而 900 与 901 **是同一台物理中继**(43.142.115.242)⇒ ⇒ 数据面中继实际上只有一个
    ⇒ ⇒ 自建中继一挂, 单位节点的数据面是**断**(不是降级)⇒ ⇒ 这是一条单点。
  ⇒ ⇒ 放行公共 DERP ⇒ ⇒ 单位节点可选用整个公共舰队 ⇒ ⇒ 单点消掉 ⇒ ⇒ **零成本**。

⚠ 为什么是**精确正则**而不是通配 `*.tailscale.com`:
  通配会把 login/log/controlplane 之外的子域一并放进来 ⇒ ⇒ 暴露面扩大
  ⇒ ⇒ 代理离「开放代理」更近一步。
  ⇒ ⇒ 只放行 `derp<数字><可选小写字母>.tailscale.com` 这一族 ⇒ ⇒ 锚定 ⇒ ⇒ 误放行面为零。

契约(逐条钉住):
  ① 正则必须覆盖**实测的 93 个**公共 DERP 主机名(快照在下面)⇒ ⇒ 一个都不许漏。
  ② 正则必须**不**匹配任何非 DERP 主机名(含控制面四个、含各种近似域名)⇒ ⇒ 暴露面不扩大。
  ③ 公共 DERP 只走 **443**(公共 DERP 的端口)⇒ ⇒ 8443 等一律不放行。
  ④ 公共 DERP 走 **SOCKS 上行**那一条路径 ⇒ ⇒ 直连路径只认写死的主机名。
  ⑤ 精确主机名集合 `DEFAULT_ALLOW_HOSTS` **不许**被塞进公共 DERP
     ⇒ ⇒ 它们只能由正则放行 ⇒ ⇒ 名单与规则两者的职责不混。

⚠⚠⚥ 2026-12-10 追加第三层「舰队自建 DERP」(台账 §0.60):
  公共 DERP 只解决了「能不能连上某台公共中继」, 没解决「能不能连上**我们自己那台**中继」
  ⇒⇒ 站点没有出网时只能落到公共 DERP(实测 sfo)⇒⇒ 与对端(bjc)不在同一台中继 ⇒⇒ 中继不通。
  ⇒⇒ 新增第三层 `DEFAULT_ALLOW_FLEET_DERP_HOSTS`(只含我们自己的中继端点, 且必须是
     直连名单的**子集**)⇒⇒ 暴露面口径不变, 但站点能用回自己的中国中继。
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

# ⚠ 2026-12-10 实测快照: 取自中枢 `tailscale debug derp-map` 的公共 region 全部节点。
#   ⇒ ⇒ 这是「公共 DERP 主机名长什么样」的**权威记录**⇒ ⇒ 正则必须覆盖它。
#   ⚠ 快照会过时(Tailscale 会加新 region)⇒ ⇒ 但正则是**按形态**写的 ⇒ ⇒ 新主机名自动被覆盖
#   ⇒ ⇒ 这份快照的作用是「形态没写歪」的证据, 不是「名单不许变」的锁。
MEASURED_PUBLIC_DERP_HOSTS = (
    "derp1f", "derp1g", "derp1h", "derp1i", "derp1j", "derp1k",
    "derp2d", "derp2e", "derp2f",
    "derp3e", "derp3f", "derp3g", "derp3h",
    "derp4f", "derp4g", "derp4h", "derp4i", "derp4j", "derp4k", "derp4l",
    "derp5e", "derp5f", "derp5g",
    "derp6b", "derp6c", "derp6d",
    "derp7e", "derp7f", "derp7g", "derp7h",
    "derp8e", "derp8f", "derp8g",
    "derp9d", "derp9e", "derp9f",
    "derp10b", "derp10c", "derp10d",
    "derp11e", "derp11f", "derp11g",
    "derp12d", "derp12e", "derp12f",
    "derp13b", "derp13c", "derp13d",
    "derp14b", "derp14c", "derp14d", "derp14e",
    "derp15b", "derp15c", "derp15d",
    "derp16b", "derp16c", "derp16d",
    "derp17b", "derp17c", "derp17d",
    "derp18b", "derp18c", "derp18d",
    "derp19b", "derp19c", "derp19d",
    "derp20b", "derp20c", "derp20d",
    "derp21b", "derp21c", "derp21d",
    "derp22b", "derp22c", "derp22d",
    "derp23b", "derp23c", "derp23d",
    "derp25b", "derp25c", "derp25d",
    "derp26b", "derp26c", "derp26d",
    "derp27b", "derp27c", "derp27d", "derp27e",
    "derp28b", "derp28c", "derp28d", "derp28e",
)


class PublicDerpPattern(unittest.TestCase):
    """①② 正则的覆盖与误放行。"""

    def test_pattern_is_anchored(self):
        """⚠ 必须锚定 ⇒ ⇒ 不许出现 `*` 通配 ⇒ ⇒ 暴露面不许扩大。"""
        source = proxy.DERP_HOST_PATTERN.pattern
        self.assertTrue(source.startswith("^"), "正则必须从行首锚定")
        self.assertTrue(source.endswith("$"), "正则必须在行尾锚定")
        self.assertNotIn("*", source.replace("\\d", ""), "正则里不许有 `*` 通配")

    def test_covers_every_measured_public_derp_host(self):
        """① 实测的 93 个一个都不许漏 ⇒ ⇒ 漏一个 = 那台 DERP 永远用不上。"""
        missed = [h for h in MEASURED_PUBLIC_DERP_HOSTS
                  if not proxy.DERP_HOST_PATTERN.match(f"{h}.tailscale.com")]
        self.assertEqual(missed, [], f"这些公共 DERP 主机名没被覆盖: {missed}")
        self.assertEqual(len(MEASURED_PUBLIC_DERP_HOSTS), 93,
                         "实测快照的条数变了 ⇒ ⇒ 请重新核对中枢的 derp-map 并更新本文件")

    def test_rejects_non_derp_hosts(self):
        """② 误放行面必须为零 ⇒ ⇒ 包括控制面四个与各种近似域名。"""
        negatives = [
            # 控制面四个(精确名单已经放行, 但**不许**由正则兜底放行别的尾巴域)
            "login.tailscale.com", "log.tailscale.com", "log.tailscale.io",
            "controlplane.tailscale.com", "tailscale.com",
            # 形态不对
            "derp.tailscale.com", "derp.tailscale.io",
            "derpX1.tailscale.com", "derp1.tailscale.com.cn",
            # 前缀/后缀攻击
            "evil-derp1.tailscale.com", "derp1f.tailscale.com.evil.com",
            "derp1f.tailscale.como", "derp1f.evil.com",
            # 完全无关
            "example.com", "derp.fshwjw.top",
        ]
        leaked = [n for n in negatives if proxy.DERP_HOST_PATTERN.match(n)]
        self.assertEqual(leaked, [], f"正则误放行了这些主机名: {leaked}")

    def test_uppercase_and_trailing_dot_are_normalized(self):
        """⚠ CONNECT 里的主机名大小写与尾点都要归一 ⇒ ⇒ 否则会被误拒。"""
        self.assertTrue(proxy.is_allowed("DERP20C.Tailscale.COM.", 443))


class PublicDerpRouting(unittest.TestCase):
    """③④⑤ 走哪条路、哪个端口、名单与规则的职责。"""

    def test_public_derp_is_allowed_on_443(self):
        self.assertTrue(proxy.is_allowed("derp20c.tailscale.com", 443))
        self.assertTrue(proxy.is_allowed("derp3g.tailscale.com", 443))

    def test_public_derp_is_not_allowed_on_other_ports(self):
        """③ 公共 DERP 只跑 HTTPS(443)⇒ ⇒ 80/8443/22 一律不放行。

        (8443 是我们自建那一支的端口; 80 对公共 DERP 没有意义 ⇒ ⇒ 按最小暴露来。)
        """
        for port in (8443, 22, 80, 8080):
            with self.subTest(port=port):
                self.assertFalse(proxy.is_allowed("derp20c.tailscale.com", port))

    def test_public_derp_is_not_on_the_direct_path(self):
        """④ 直连路径只认写死的主机名 ⇒ ⇒ 公共 DERP 一律走 SOCKS 上行。"""
        self.assertFalse(
            proxy.is_allowed("derp20c.tailscale.com", 443,
                             allow_hosts=proxy.DEFAULT_DIRECT_HOSTS,
                             allow_ports=proxy.DEFAULT_DIRECT_PORTS,
                             allow_patterns=()),
        )
        # ⇒ ⇒ 但自建那一支仍在直连名单里(回滚到 bd-bj 时要用)
        self.assertTrue(
            proxy.is_allowed("derp.fshwjw.top", 8443,
                             allow_hosts=proxy.DEFAULT_DIRECT_HOSTS,
                             allow_ports=proxy.DEFAULT_DIRECT_PORTS,
                             allow_patterns=()),
        )

    def test_exact_host_set_stays_small(self):
        """⑤ 精确名单不许被公共 DERP 撑大 ⇒ ⇒ 名单与规则两者的职责不混。"""
        control_plane = {"controlplane.tailscale.com", "login.tailscale.com",
                         "log.tailscale.com", "log.tailscale.io"}
        self.assertEqual(set(proxy.DEFAULT_ALLOW_HOSTS), control_plane,
                         "精确名单只该有控制面四个 ⇒ ⇒ 公共 DERP 由正则放行, 不进名单")
        self.assertFalse(any(h.startswith("derp") for h in proxy.DEFAULT_ALLOW_HOSTS),
                         "公共 DERP 不许进精确名单")

    def test_retired_self_built_derp_still_absent(self):
        """⚠ 已退役的自建 DERP 域名不许借这次改动被加回来。"""
        for host in ("derp-bj.fshwjw.top", "derp-light.fshwjw.top"):
            with self.subTest(host=host):
                self.assertNotIn(host, proxy.DEFAULT_DIRECT_HOSTS)
                self.assertFalse(proxy.is_allowed(host, 8443,
                                                  allow_hosts=proxy.DEFAULT_DIRECT_HOSTS,
                                                  allow_ports=proxy.DEFAULT_DIRECT_PORTS,
                                                  allow_patterns=()))


class FleetDerpUpstreamTier(unittest.TestCase):
    """⚠⚠⚥ 舰队**自建 DERP** 那一层(2026-12-10 实测, 台账 §0.60)。

    ⚠ 为什么必须有这一层(实测, 不是推断):
      · 控制台 region 900(shanghai) 与 901(bjc)**都指向** derp.fshwjw.top,
        节点形态 = HostName=derp.fshwjw.top / 无 IPv4 ⇒⇒ tailscaled 按**主机名**拨号、端口 8443。
      · 这两个 region 原本只在**直连**名单里 ⇒⇒ 站点没有出网时直连必失败
        ⇒⇒ 站点只能退到公共 DERP(实测中枢落到 sfo)⇒⇒ 与对端(bjc)**不在同一台中继**
        ⇒⇒ 数据面中继不通(实测: 中枢 status 里 home-pc-01 显示 relay "bjc",
           而 `tailscale ping 100.64.43.36` 超时)。
      ⇒⇒ 把这几个端点放进**上行**层, 站点才能用回自己那台中国中继。

    ⚠ 暴露面口径: 这一层**只能是「我们已经拥有的那几台中继」**
      ⇒⇒ 上行放行的端点集必须是直连名单的**子集** ⇒⇒ 不许借这一层放行任何新主机。
    """

    def test_fleet_derp_endpoints_are_allowed_on_the_upstream_tier(self):
        """在役与倒备那几台 ⇒⇒ 上行(借道)也必须能到。"""
        for host in ("derp.fshwjw.top", "43.142.115.242",
                     "derp-bj2.fshwjw.top", "120.48.23.127",
                     "176.122.177.208", "143.203.52.36", "43.173.115.36"):
            for port in (443, 8443, 9443):
                with self.subTest(host=host, port=port):
                    self.assertTrue(proxy.is_allowed(host, port),
                                    f"舰队自建 DERP {host}:{port} 上行放行不了 ⇒⇒ "
                                    f"站点只能用公共 DERP ⇒⇒ 与对端不同中继 ⇒⇒ 中继不通")

    def test_fleet_derp_ports_stay_minimal(self):
        """⚠ 只放 443/8443/9443 ⇒⇒ 别的端口一律拒(暴露面按最小)。"""
        for port in (80, 22, 8080, 9000, 5432, 9444):
            with self.subTest(port=port):
                self.assertFalse(proxy.is_allowed("derp.fshwjw.top", port))

    def test_fleet_tier_does_not_become_an_open_proxy(self):
        """⚠⚠ 随便一个 IP / 域名都不许被这一层放行 ⇒⇒ 否则代理离「开放代理」只差一步。"""
        for host in ("1.2.3.4", "8.8.8.8", "example.com", "tailscale.com",
                     "derp.fshwjw.top.evil.com", "evil-derp.fshwjw.top"):
            with self.subTest(host=host):
                self.assertFalse(proxy.is_allowed(host, 443))

    def test_fleet_tier_is_a_subset_of_the_direct_tier(self):
        """⚠⚠⚥ 上行放行的端点必须**已经**在直连名单里 ⇒⇒ 这一层不扩大暴露面。"""
        self.assertTrue(
            set(proxy.DEFAULT_ALLOW_FLEET_DERP_HOSTS) <= set(proxy.DEFAULT_DIRECT_HOSTS),
            "上行层出现了直连名单之外的端点 ⇒⇒ 暴露面被扩大了: "
            f"{sorted(set(proxy.DEFAULT_ALLOW_FLEET_DERP_HOSTS) - set(proxy.DEFAULT_DIRECT_HOSTS))}")

    def test_fleet_tier_is_independently_switchable(self):
        """⚠ 那一层必须能**单独**关掉 ⇒⇒ 直连路径只认写死的主机名(职责不混)。"""
        self.assertFalse(
            proxy.is_allowed("derp.fshwjw.top", 8443,
                             allow_hosts=(), allow_ports=(),
                             allow_patterns=(), allow_pattern_ports=(),
                             fleet_derp_hosts=(), fleet_derp_ports=()),
            "舰队 DERP 那一层关掉后仍然放行 ⇒⇒ 层次没分开")

    def test_retired_self_built_derp_stays_out_of_the_fleet_tier(self):
        """⚠ 已退役的两条自建域名(derp-bj / derp-light)不许借这次改动进来。"""
        for host in ("derp-bj.fshwjw.top", "derp-light.fshwjw.top"):
            with self.subTest(host=host):
                self.assertNotIn(host, proxy.DEFAULT_ALLOW_FLEET_DERP_HOSTS)
                self.assertFalse(proxy.is_allowed(host, 8443))


if __name__ == "__main__":
    unittest.main()
