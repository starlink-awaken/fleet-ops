"""ops_console 探针地址口径的契约测试（2026-12-23）。

背景（实测，非推断）：第六轮 ops_selfcheck 报「观测受限 35/60」，逐项复核后确认
**绝大多数是假盲** —— 探针按错的地址口径去问服务，服务其实活着。四条口径钉死如下：

  ① 本机 serve 服务 → 127.0.0.1:<local_port>（**不是** vip_port：vip_port=80 是对外端口）
  ② 远端 serve+VIP → VIP 的 100.x 字面量 + <vip>.ts.net 的 Host 头
     （注册表 host 字段是 **access_name**，不能当 MagicDNS 名用：unit-ops-02 ≠ genesis-obs-01）
  ③ 远端 native → <address>:<local_port>
  ④ 本机 native → 回环优先、tailnet IP 兜底（两种绑定都真实存在：
     ops-origin 只绑回环 / fleet-ntfy 只绑 tailnet IP）
  ⑤ 远端 serve 无 VIP（节点自有 serve，如 code-server-unit-mac-02）→ 节点 100.x 字面量
     + 节点 FQDN 的 Host 头（tailscaled 按 Host 做 vhost 匹配：裸 IP 无 Host 头会被判 404），
     字面量连不上再回落 FQDN URL

外加两条诚实性约束（不许把问题洗掉）：
  · 本机目标连不上 = **真 DOWN**（ACL 管不到自己 ⇒ 不许标「观测受限」）
  · 跨机目标连不上 = DOWN + observer_blind（可能是 ACL，但连接失败的事实不掩饰）
  · HTTP 层有应答 ⇒ 该候选终局，不许再换候选把真应答掩盖成别的形态

用例 hermetic：临时注册表 + 内存清单 + mock 网络层 ⇒ 不碰任何真实机器。
"""

import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import ops_console  # noqa: E402

REGISTRY_TPL = """
schema = 1

[[service]]
name = "local-serve"
host = "unit-ops-01"
address = "100.111.221.105"
local_port = 3000
vip_port = 80
expose = "serve"
protocol = "http"
health_path = "/api/overview"
vip = "svc:local-serve"
tier = "T0"

[[service]]
name = "remote-vip"
host = "unit-ops-02"
address = "100.108.26.53"
local_port = 9090
vip_port = 9090
expose = "serve"
protocol = "http"
health_path = "/-/healthy"
vip = "svc:remote-vip"
tier = "T0"

[[service]]
name = "remote-serve-novip"
host = "unit-ops-02"
address = "100.108.26.53"
local_port = 9200
vip_port = 80
expose = "serve"
protocol = "http"
health_path = "/healthz"
tier = "T1"

[[service]]
name = "remote-native"
host = "mobile-mac-01"
address = "100.68.80.44"
local_port = 8000
expose = "native"
protocol = "http"
health_path = "/v1/models"
tier = "T1"

[[service]]
name = "local-native"
host = "unit-ops-01"
address = "100.111.221.105"
local_port = 8080
expose = "native"
protocol = "http"
health_path = "/v1/health"
tier = "T0"
"""

# inventory/hosts.toml 的最小切片：access_name 与 tailnet_name **不同名**（真实形态）
HOSTS = [
    {"id": "infra-ops-01", "access_name": "unit-ops-01",
     "tailnet_name": "unit-ops-01", "tailnet_ip": "100.111.221.105"},
    {"id": "genesis-obs-01", "access_name": "unit-ops-02",
     "tailnet_name": "genesis-obs-01", "tailnet_ip": "100.108.26.53"},
]

VIP_IPS = {"svc:remote-vip": "100.96.80.6"}


class _Resp:
    """最小 HTTP 响应替身。"""

    def __init__(self, status):
        self.status = status

    def read(self, *_a):
        return b"{}"

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False


class ProbeTargetContractTest(unittest.TestCase):
    """探针问谁、怎么问 —— 四条口径 + 两条诚实性。"""

    def setUp(self):
        self._tmp = tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False, encoding="utf-8")
        self._tmp.write(REGISTRY_TPL)
        self._tmp.close()
        self._patches = [
            mock.patch.object(ops_console, "SERVICE_REGISTRY", Path(self._tmp.name)),
            mock.patch.object(ops_console, "_this_host", return_value="unit-ops-01"),
            mock.patch.object(ops_console, "_hosts_inventory", return_value=HOSTS),
            mock.patch.object(ops_console, "_vip_ip", side_effect=lambda n: VIP_IPS.get(n, "")),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        Path(self._tmp.name).unlink(missing_ok=True)

    def _run(self, handler):
        """跑一轮探测，返回 ({name: item}, 调用记录)。"""
        calls = []

        def _open(req, timeout=None, **_kw):
            url = getattr(req, "full_url", str(req))
            hdr = req.get_header("Host") if hasattr(req, "get_header") else None
            calls.append({"url": url, "host_header": hdr})
            return handler(url, hdr, len(calls))

        with mock.patch.object(ops_console._NO_PROXY, "open", side_effect=_open):
            cfg = ops_console._services_health()
        return {i["name"]: i for i in cfg["items"]}, calls

    @staticmethod
    def _ok(_url, _hdr, _n):
        return _Resp(200)

    def test_local_serve_probes_loopback_local_port(self):
        """① 本机 serve 服务探 127.0.0.1:<local_port>，不是 vip_port(=80)。"""
        items, calls = self._run(self._ok)
        urls = [c["url"] for c in calls]
        self.assertIn("http://127.0.0.1:3000/api/overview", urls)
        self.assertNotIn("http://127.0.0.1:80/api/overview", urls)
        self.assertEqual(items["local-serve"]["state"], "UP")

    def test_remote_vip_probes_vip_ip_with_vip_host_header(self):
        """② 远端 VIP 服务按 100.x 字面量探，Host 头是 VIP 名；不用 access_name 拼名。"""
        items, calls = self._run(self._ok)
        vip_calls = [c for c in calls if "100.96.80.6" in c["url"]]
        self.assertTrue(vip_calls, "VIP 服务必须按 100.x 字面量探")
        self.assertEqual(vip_calls[0]["url"], "http://100.96.80.6:9090/-/healthy")
        self.assertEqual(vip_calls[0]["host_header"], "remote-vip.starling-lungfish.ts.net")
        self.assertNotIn("unit-ops-02", vip_calls[0]["url"])
        self.assertEqual(items["remote-vip"]["state"], "UP")

    def test_access_name_is_not_used_as_magicdns_name(self):
        """⑤ 无 VIP 的远端 serve：按 100.x 字面量探，Host 头用真实 tailnet 名（access_name ≠ tailnet_name）。"""
        items, calls = self._run(self._ok)
        urls = [c["url"] for c in calls]
        novip = [c for c in calls if "/healthz" in c["url"]]
        self.assertTrue(novip, "无 vip 的远端 serve 必须被探测")
        self.assertEqual(novip[0]["url"], "http://100.108.26.53:80/healthz")
        self.assertEqual(novip[0]["host_header"], "genesis-obs-01.starling-lungfish.ts.net")
        self.assertFalse([u for u in urls if "unit-ops-02.starling-lungfish" in u],
                         "access_name 不是 MagicDNS 名，不得用来拼 URL")
        self.assertEqual(items["remote-serve-novip"]["state"], "UP")

    def test_remote_serve_falls_back_to_fqdn_when_ip_unreachable(self):
        """⑤ 字面量连不上时回落 FQDN URL（单位网节点可能缺 MagicDNS / IP 可能不通）。"""

        def _handler(url, _hdr, _n):
            if url.startswith("http://100.108.26.53:80"):
                raise urllib.error.URLError("timed out")
            return _Resp(200)

        items, calls = self._run(_handler)
        novip = [c for c in calls if "/healthz" in c["url"]]
        self.assertEqual(len(novip), 2, "字面量失败后必须再试 FQDN 候选")
        self.assertEqual(novip[0]["url"], "http://100.108.26.53:80/healthz")
        self.assertEqual(novip[1]["url"], "http://genesis-obs-01.starling-lungfish.ts.net:80/healthz")
        self.assertEqual(items["remote-serve-novip"]["state"], "UP")

    def test_remote_native_probes_address_and_local_port(self):
        """③ 远端 native 服务探 <address>:<local_port>。"""
        _items, calls = self._run(self._ok)
        self.assertIn("http://100.68.80.44:8000/v1/models", [c["url"] for c in calls])

    def test_local_native_falls_back_to_tailnet_ip(self):
        """④ 本机 native：回环不通时回退到 tailnet IP（fleet-ntfy 只绑 tailnet IP）。"""

        def _handler(url, _hdr, _n):
            # 只让「回环」这一形态失败（按 URL 判定，不靠调用序号：并发下序号不稳）
            if url.startswith("http://127.0.0.1:8080"):
                raise urllib.error.URLError("refused")
            return _Resp(200)

        items, calls = self._run(_handler)
        local_native = [c["url"] for c in calls if "8080" in c["url"]]
        self.assertEqual(len(local_native), 2, "本机 native 必须有回环 + tailnet IP 两个候选")
        self.assertEqual(local_native[0], "http://127.0.0.1:8080/v1/health")
        self.assertEqual(local_native[1], "http://100.111.221.105:8080/v1/health")
        self.assertEqual(items["local-native"]["state"], "UP")
        self.assertEqual(items["local-native"]["probe_scope"], "local")

    def test_local_failure_is_real_down_not_observer_blind(self):
        """本机目标连不上 = 真 DOWN（不许标「观测受限」把真挂洗掉）。"""

        def _handler(_url, _hdr, _n):
            raise urllib.error.URLError("refused")

        items, _calls = self._run(_handler)
        item = items["local-serve"]
        self.assertEqual(item["state"], "DOWN")
        self.assertNotIn("observer_blind", item, "本机目标失败不许标观测受限")

    def test_remote_failure_is_observer_blind(self):
        """跨机目标连不上 = DOWN + observer_blind（可能是 ACL，但失败事实不掩饰）。"""

        def _handler(_url, _hdr, _n):
            raise urllib.error.URLError("timed out")

        items, _calls = self._run(_handler)
        item = items["remote-native"]
        self.assertEqual(item["state"], "DOWN")
        self.assertTrue(item.get("observer_blind"))
        self.assertEqual(item["probe_scope"], "remote")

    def test_http_answer_is_final_no_candidate_fallback(self):
        """HTTP 层有应答 ⇒ 该候选终局，不许再换候选把真应答掩盖掉。"""

        def _handler(_url, _hdr, _n):
            raise urllib.error.HTTPError("http://x", 404, "Not Found", hdrs=None, fp=None)

        items, calls = self._run(_handler)
        local_native = [c for c in calls if "8080" in c["url"]]
        self.assertEqual(len(local_native), 1, "有应答就不再试下一个候选")
        self.assertEqual(items["local-native"]["state"], "UP_AUTH")

    def test_probe_target_is_recorded(self):
        """每个条目都要记下实际探了谁（台账取证用）。"""
        items, _calls = self._run(self._ok)
        self.assertEqual(items["local-serve"]["probe_target"],
                         "http://127.0.0.1:3000/api/overview")
        self.assertEqual(items["remote-vip"]["probe_target"],
                         "http://100.96.80.6:9090/-/healthy")

    def test_redirect_counts_as_alive(self):
        """3xx 说明服务在应答 ⇒ 算活（仓内既有口径：302 = alive）。

        2026-12-23 实测打脸：derp-tencent-sh 的 /derp/probe 回 302（服务活着），
        但 urllib 默认跟随重定向到未监听的 443 ⇒ TLS record layer failure
        ⇒ **服务活着却记成「真 DOWN」**。探针不跟随跳转 + 3xx 算活 ⇒ 纠正。
        """

        def _handler(_url, _hdr, _n):
            raise urllib.error.HTTPError("http://x", 302, "Found", hdrs=None, fp=None)

        items, _calls = self._run(_handler)
        item = items["remote-native"]
        self.assertEqual(item["state"], "UP_AUTH")
        self.assertEqual(item["http"], 302)
        self.assertNotIn("observer_blind", item, "3xx 是有应答，不该算受限")
        self.assertIn("3xx", item.get("note", ""))

    def test_probe_opener_does_not_follow_redirects(self):
        """探针 opener 必须装着「不跟随 3xx」的 handler。

        否则 urllib 会替服务做跳转决策，把「在应答」变成「追到未监听端口后的失败」。
        """
        handlers = [h for h in ops_console._NO_PROXY.handlers
                    if isinstance(h, urllib.request.HTTPRedirectHandler)]
        self.assertTrue(handlers, "探针 opener 缺少 HTTPRedirectHandler")
        for h in handlers:
            self.assertIsNone(h.redirect_request(None, None, 302, "Found", {}, "http://x/"),
                              "探针期不得跟随重定向")


if __name__ == "__main__":
    unittest.main()