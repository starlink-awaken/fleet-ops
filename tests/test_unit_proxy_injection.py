"""tools/enable-unit-tailscale-proxy.sh 的口径契约(Linux 站点机侧)。

事故背景(2026-12-10 中枢侧实测): 单位站点断 WAN 之后, Linux 站点机的 tailscaled
**一个接一个掉出控制面**(bot-05~08 / unit-ops-01 / unit-hv-03 / unit-vm-01~02 等),
LastSeen 全停在 `2026-12-10T10:26:04Z`。两条原因都实测到了:

1. **代理地址过期**: 掉线节点 bot-05 的 drop-in 指着 `192.168.77.31:17890`
   ⇒⇒ 那台代理早就搬走了(现在在 exec-host-01 = `192.168.77.10:17890`)⇒⇒ tailscaled
   每天都在连一个**不存在的代理**⇒⇒ 控制面永远上不去。
2. ⚠⚠⚥ **NO_PROXY 里带着自建 DERP 端点**(在线节点 bot-02 的 drop-in 里也有):
   站点 WAN 断 ⇒⇒ 直连必败 ⇒⇒ 写进 NO_PROXY 就是让 tailscaled **绕过**救援代理去直连
   ⇒⇒ 站点退回公共 DERP ⇒⇒ 与对端不同中继 ⇒⇒ 数据面不通
   ⇒⇒ 也就是把 §0.60 刚修好的「站点用回自己的中国中继」打回原形。
   (macOS 侧已在 2026-12-10 修掉, 见 tests/test_macos_hardening_scripts.py;
    ⇒⇒ **Linux 侧这条坑一直没人修** ⇒⇒ 本用例把它钉住。)

契约(静态钉住脚本内容, 不真跑 —— 脚本要 root + systemctl, 不能在 CI 里执行):
  * NO_PROXY 只覆盖本地/局域网/tailnet/MagicDNS, **不许**出现任何 DERP 端点
  * 默认代理指向 exec-host-01(192.168.77.10), 不许指向已下线的 .31
"""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tools" / "enable-unit-tailscale-proxy.sh"

DERP_ENDPOINTS = ("derp.fshwjw.top", "derp-bj.fshwjw.top", "derp-bj2.fshwjw.top",
                  "derp-light.fshwjw.top", "120.48.23.127", "176.122.177.208",
                  "143.203.52.36", "43.173.115.36")
REQUIRED_NO_PROXY = ("localhost", "127.0.0.1", "192.168.0.0/16", "10.0.0.0/8",
                     "100.64.0.0/10", ".ts.net")

# Linux unit nodes: control-plane goes through the exec-host-01 direct-first proxy
# (proven 2026-12-21: unit LAN NAT drops long-lived direct HTTPS after ~2min;
#  proxy path held 21+ consecutive healthy samples vs direct going stale every 2-3min).
CONTROL_PLANE_DOMAINS = ("controlplane.tailscale.com", "login.tailscale.com")

LINUX_POLICY_SCRIPTS = (
    ROOT / "tools" / "enable-unit-tailscale-proxy.sh",
    ROOT / "tools" / "onboard-unit-linux.sh",
    ROOT / "tools" / "deploy-unit-nas-tailscale.sh",
    ROOT / "tools" / "apply-genesis-obs-tailscale-proxy.sh",
)

MAC_POLICY_SCRIPTS = (
    ROOT / "tools" / "enable-macos-tailscale-proxy.sh",
)

POLICY_SCRIPTS = LINUX_POLICY_SCRIPTS + MAC_POLICY_SCRIPTS


def extract_no_proxy(text: str) -> list[str]:
    match = re.search(
        r'^(?:NO_PROXY_VAL="([^"]+)"|Environment="NO_PROXY=([^"]+)")',
        text,
        re.M,
    )
    if not match:
        raise AssertionError("脚本里必须有 NO_PROXY_VAL 或 Environment=NO_PROXY")
    value = match.group(1) or match.group(2)
    return [item.strip() for item in value.split(",") if item.strip()]


class UnitProxyPolicySourcesTest(unittest.TestCase):
    def test_all_installers_keep_derp_proxied(self):
        for script in POLICY_SCRIPTS:
            with self.subTest(script=script.name):
                no_proxy = extract_no_proxy(script.read_text(encoding="utf-8"))
                for item in REQUIRED_NO_PROXY:
                    self.assertIn(item, no_proxy, f"{script.name}: NO_PROXY 必须保留 {item}")
                for endpoint in DERP_ENDPOINTS:
                    self.assertNotIn(
                        endpoint,
                        no_proxy,
                        f"{script.name}: {endpoint} 不许进 NO_PROXY，必须保留 DERP 救援代理",
                    )

    def test_linux_installers_route_control_plane_through_proxy(self):
        """Linux 单位节点: 控制面经 exec-host-01 direct-first 代理(2026-12-21 实测)。

        单位 LAN NAT 对直连长连接约 2 分钟断开; 代理路径 21+ 连续健康采样。
        所以 Linux 安装器的 NO_PROXY 里**不许**出现控制面域名。
        """
        for script in LINUX_POLICY_SCRIPTS:
            with self.subTest(script=script.name):
                no_proxy = extract_no_proxy(script.read_text(encoding="utf-8"))
                for domain in CONTROL_PLANE_DOMAINS:
                    self.assertNotIn(
                        domain,
                        no_proxy,
                        f"{script.name}: {domain} 不许进 Linux NO_PROXY（控制面走代理）",
                    )


class UnitProxyInjectionTest(unittest.TestCase):
    def setUp(self):
        self.text = SCRIPT.read_text(encoding="utf-8")
        match = re.search(r'^Environment="NO_PROXY=([^"]+)"', self.text, re.M)
        self.assertIsNotNone(match, "脚本里必须有 Environment=\"NO_PROXY=...\"")
        self.no_proxy = [item.strip() for item in match.group(1).split(",") if item.strip()]

    def test_no_derp_endpoint_may_appear_in_no_proxy(self):
        """⚠⚠⚥ DERP 端点进 NO_PROXY ⇒⇒ tailscaled 绕过救援代理直连 ⇒⇒ §0.60 打回原形。"""
        for endpoint in DERP_ENDPOINTS:
            self.assertNotIn(endpoint, self.no_proxy,
                             f"{endpoint} 不许进 NO_PROXY ⇒⇒ 会绕过救援代理去直连")

    def test_no_proxy_keeps_local_lan_and_tailnet(self):
        for item in REQUIRED_NO_PROXY:
            self.assertIn(item, self.no_proxy, f"NO_PROXY 必须保留 {item}")

    def test_default_proxy_points_at_exec_host_01(self):
        """默认代理必须是 exec-host-01(192.168.77.10)⇒⇒ 不许指向已退役的 .31。"""
        match = re.search(r'^PROXY_URL="\$\{1:-([^}]+)\}"', self.text, re.M)
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1), "http://192.168.77.10:17890")
        # ⚠ 退役实例(192.168.77.31)的地址**只许出现在警示注释里**, 不许出现在任何代理 URL
        #   (它是个没有上游的纯黑洞: 端口开着但一律 000 ⇒⇒ 指向它的机器必然掉线)
        self.assertNotIn("http://192.168.77.31", self.text,
                         "脚本里不许再把任何代理 URL 指向已退役的 192.168.77.31")
        self.assertIn("192.168.77.31", self.text,
                      "退役地址必须留在警示注释里 ⇒⇒ 下一个人才看得见为什么不能指它")

    def test_dropin_is_written_atomically(self):
        """写 drop-in 必须"临时文件 + 原子替换"⇒⇒ 不许留半截配置把 tailscaled 拖死。"""
        self.assertIn("${DROPIN_FILE}.tmp", self.text)
        self.assertRegex(self.text, r'mv\s+"\$\{DROPIN_FILE\}\.tmp"\s+"\$DROPIN_FILE"')


if __name__ == "__main__":
    unittest.main()
