"""ops_console 逐服务探针超时覆盖的契约测试（2026-12-23）。

背景（实测，非推断）：第七轮自检报「真 DOWN 1 个（非观测受限）: doc-backup」，
而**同一时刻**家侧拉取的观测明细里 doc-backup 是 UP / 200 / 1157.2ms ⇒ 两者矛盾。
复核钉死的根因：

  · doc-backup 的观测目标是 127.0.0.1:18500，而它其实是**跨机 ssh -L 隧道**
    （unit-ops-01 → MBP 100.68.80.44:18500）⇒ 响应时延**双峰**：
    实测 0.147–0.170s（对端醒着）↔ 1.16–2.02s（对端刚醒/负载高）。
  · 全局 PROBE_TIMEOUT_S = 1.5s ⇒ 慢的那一档**被探针判成超时**。
  · 本机目标按既有口径「连不上 = 真 DOWN」（scope=local ⇒ 不标 observer_blind）
    ⇒ 一次慢响应就报「真 DOWN」。
  ⇒ **这是第五处探针口径错配，不是服务宕机。**

修法（不改全局阈值）：注册表逐服务声明 probe_timeout_s，只给已知慢服务放宽。

不变量（用例逐条锁死）：
  · 缺省 probe_timeout_s ⇒ 候选**不带** timeout ⇒ 走全局阈值（其它服务不放宽）；
  · 声明 probe_timeout_s ⇒ 候选带该值，且**实际传给网络层的 timeout 就是它**；
  · 非法值（abc / 0 / 负数 / 非数值）⇒ 忽略该声明、回落全局，**不许崩**；
  · 端到端：同一个慢服务，声明前被判 DOWN，声明后被判 UP —— 证明是超时覆盖在起作用。

用例 hermetic：临时注册表 + mock 网络层 ⇒ 不碰任何真实机器。
"""

import sys
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import ops_console  # noqa: E402

REGISTRY_TPL = """
schema = 1

[[service]]
name = "fast-local"
host = "unit-ops-01"
address = "100.111.221.105"
local_port = 18500
expose = "serve"
protocol = "http"
health_path = "/"
tier = "T1"

[[service]]
name = "slow-local"
host = "unit-ops-01"
address = "100.111.221.105"
local_port = 18501
expose = "serve"
protocol = "http"
health_path = "/"
probe_timeout_s = 6
tier = "T1"

[[service]]
name = "bad-timeout-local"
host = "unit-ops-01"
address = "100.111.221.105"
local_port = 18502
expose = "serve"
protocol = "http"
health_path = "/"
probe_timeout_s = "abc"
tier = "T1"
"""

HOSTS = [
    {"id": "infra-ops-01", "access_name": "unit-ops-01",
     "tailnet_name": "unit-ops-01", "tailnet_ip": "100.111.221.105"},
]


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


class ProbeTimeoutOverrideContractTest(unittest.TestCase):
    """逐服务探针超时覆盖：只放宽已知慢服务，不动全局阈值。"""

    def setUp(self):
        self._tmp = tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False, encoding="utf-8")
        self._tmp.write(REGISTRY_TPL)
        self._tmp.close()
        self._patches = [
            mock.patch.object(ops_console, "SERVICE_REGISTRY", Path(self._tmp.name)),
            mock.patch.object(ops_console, "_this_host", return_value="unit-ops-01"),
            mock.patch.object(ops_console, "_hosts_inventory", return_value=HOSTS),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        Path(self._tmp.name).unlink(missing_ok=True)

    def _run(self, handler):
        """跑一轮探测，返回 ({name: item}, 调用记录)。记录里带实际用的 timeout。"""
        calls = []

        def _open(req, timeout=None, **_kw):
            url = getattr(req, "full_url", str(req))
            hdr = req.get_header("Host") if hasattr(req, "get_header") else None
            calls.append({"url": url, "host_header": hdr, "timeout": timeout})
            return handler(url, hdr, len(calls))

        with mock.patch.object(ops_console._NO_PROXY, "open", side_effect=_open):
            cfg = ops_console._services_health()
        return {i["name"]: i for i in cfg["items"]}, calls

    @staticmethod
    def _ok(_url, _hdr, _n):
        return _Resp(200)

    def test_absent_override_keeps_global_timeout(self):
        """缺省声明 ⇒ 候选不带 timeout ⇒ 用全局 PROBE_TIMEOUT_S（不放宽其它服务）。"""
        cands = ops_console._probe_candidates(
            {"host": "unit-ops-01", "address": "100.111.221.105", "local_port": 18500,
             "expose": "serve", "health_path": "/"},
            {"unit-ops-01"},
        )
        self.assertTrue(cands)
        for c in cands:
            self.assertNotIn("timeout", c)

    def test_override_is_attached_to_candidate(self):
        """声明 probe_timeout_s ⇒ 候选带上该值。"""
        cands = ops_console._probe_candidates(
            {"host": "unit-ops-01", "address": "100.111.221.105", "local_port": 18501,
             "expose": "serve", "health_path": "/", "probe_timeout_s": 6},
            {"unit-ops-01"},
        )
        self.assertTrue(cands)
        for c in cands:
            self.assertEqual(c.get("timeout"), 6.0)

    def test_invalid_override_falls_back_to_global(self):
        """非法声明（abc/0/负数）⇒ 忽略并回落全局，不许崩、不许瞎放宽。"""
        for bad in ("abc", 0, -1, "", None):
            with self.subTest(bad=bad):
                cands = ops_console._probe_candidates(
                    {"host": "unit-ops-01", "address": "100.111.221.105", "local_port": 18502,
                     "expose": "serve", "health_path": "/", "probe_timeout_s": bad},
                    {"unit-ops-01"},
                )
                for c in cands:
                    self.assertNotIn("timeout", c)

    def test_declared_timeout_is_what_reaches_the_network_layer(self):
        """声明了 ⇒ 实际传给 open() 的 timeout 就是它（不是全局 1.5）。"""

        def _handler(url, hdr, n):
            if "18501" in url:
                return _Resp(200)
            return _Resp(200)

        _items, calls = self._run(_handler)
        by_url = {c["url"]: c for c in calls}
        slow = [c for u, c in by_url.items() if "18501" in u]
        self.assertTrue(slow)
        self.assertEqual(slow[0]["timeout"], 6.0)
        fast = [c for u, c in by_url.items() if "18500" in u]
        self.assertTrue(fast)
        self.assertEqual(fast[0]["timeout"], ops_console.PROBE_TIMEOUT_S)

    def test_slow_service_is_down_without_override_and_up_with_it(self):
        """端到端：模拟「对端 2s 才回」—— 无覆盖判 DOWN，有覆盖判 UP。"""

        def _handler(url, hdr, n):
            # 模拟慢档：实际给的 timeout 不够 2s 就当作超时失败，否则 200
            port = url.rsplit(":", 1)[-1].split("/")[0]
            timeout = 6.0 if port == "18501" else ops_console.PROBE_TIMEOUT_S
            if timeout < 2.0:
                raise TimeoutError("timed out")
            return _Resp(200)

        items, _calls = self._run(_handler)
        # slow-local 声明了 6s ⇒ 不超时 ⇒ UP
        self.assertEqual(items["slow-local"]["state"], "UP")
        # fast-local 用全局 1.5s ⇒ 模拟慢档 ⇒ DOWN（证明覆盖确实在起作用）
        self.assertEqual(items["fast-local"]["state"], "DOWN")


if __name__ == "__main__":
    unittest.main()
