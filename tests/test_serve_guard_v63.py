"""serve_guard V6.3 的回归测试。

覆盖 2026-12-10 修正的三个缺陷：
1. socket 硬编码 → 自适应
2. 期望硬编码 → 从注册表派生（按本机 tailnet IP）
3. 无 TOML 解析器时静默放行（假 PASS）→ 明确报错退出 2

以及基本行为：漂移检测、重建、本机无期望即通过。
"""

import importlib
import json
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest import mock

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import serve_guard  # noqa: E402


REGISTRY_TPL = """
schema = 1

[[service]]
name = "hub-panel"
host = "unit-mac-03"
address = "100.93.88.38"
local_port = 3000
expose = "serve"
protocol = "http"

[[service]]
name = "hub-obs"
host = "unit-mac-03"
address = "100.93.88.38"
local_port = 18633
expose = "serve"
protocol = "http"

[[service]]
name = "mbp-native"
host = "infer-01"
address = "100.68.80.44"
local_port = 8000
expose = "native"
protocol = "http"
"""


class ExpectedFromRegistryTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False, encoding="utf-8")
        self._tmp.write(REGISTRY_TPL)
        self._tmp.close()
        self._patches = [
            mock.patch.object(serve_guard, "SERVICE_REGISTRY", Path(self._tmp.name)),
            mock.patch.object(serve_guard, "tomllib", importlib.import_module("tomllib")
                              if sys.version_info >= (3, 11) else serve_guard.tomllib),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        Path(self._tmp.name).unlink(missing_ok=True)

    def test_derives_only_serve_entries_for_this_ip(self):
        got = serve_guard.expected_from_registry("100.93.88.38")
        self.assertEqual(got, {3000: "http://127.0.0.1:3000", 18633: "http://127.0.0.1:18633"})

    def test_other_host_gets_no_expectation(self):
        """MBP 的 IP 在注册表里只有 native 项 ⇒ 无 serve 期望（旧版会误判 FAIL）。"""
        self.assertEqual(serve_guard.expected_from_registry("100.68.80.44"), {})

    def test_unknown_ip_gets_no_expectation(self):
        self.assertEqual(serve_guard.expected_from_registry("100.1.2.3"), {})

    def test_no_toml_parser_returns_empty_not_crash(self):
        with mock.patch.object(serve_guard, "tomllib", None):
            self.assertEqual(serve_guard.expected_from_registry("100.93.88.38"), {})


class DriftDetectionTest(unittest.TestCase):
    def test_detect_missing_and_wrong_target(self):
        expected = {3000: "http://127.0.0.1:3000", 18633: "http://127.0.0.1:18633"}
        actual = {3000: "http://127.0.0.1:3000"}          # 缺 18633
        self.assertEqual(serve_guard.detect_drift(actual, expected), [18633])

    def test_wrong_target_is_drift(self):
        expected = {3000: "http://127.0.0.1:3000"}
        actual = {3000: "http://127.0.0.1:9999"}
        self.assertEqual(serve_guard.detect_drift(actual, expected), [3000])

    def test_no_drift(self):
        expected = {3000: "http://127.0.0.1:3000"}
        actual = {3000: "http://127.0.0.1:3000"}
        self.assertEqual(serve_guard.detect_drift(actual, expected), [])


class SocketResolveTest(unittest.TestCase):
    def test_missing_binary_reports_non_brew(self):
        with mock.patch.object(serve_guard, "TS_BIN", "/nonexistent/tailscale"):
            sock, reason = serve_guard.resolve_socket()
        self.assertIsNone(sock)
        self.assertIn("不存在", reason)

    def test_no_usable_socket_reports_unusable(self):
        # 所有候选都不存在时，应给出"无可用 socket"而不是当成非 brew 节点
        # ⚠ 2026-12-21 订正(hermetic): 必须把 TS_BIN 指向一个【存在的】路径 ⇒
        #   resolve_socket() 在 TS_BIN 不存在时会提前返回"非 brew 节点" ⇒ 本分支不可达 ⇒
        #   旧版依赖本机存在 /opt/homebrew/bin/tailscale ⇒ CI(ubuntu)上没有 ⇒ 把 CI 拉红。
        with mock.patch.object(serve_guard, "TS_BIN", sys.executable), \
             mock.patch.object(serve_guard, "SOCKET_CANDIDATES", [None]), \
             mock.patch.object(serve_guard, "_ts", return_value=(1, "", "refused")):
            sock, reason = serve_guard.resolve_socket()
        self.assertIsNone(sock)
        self.assertIn("无可用 socket", reason)

    def test_picks_first_working_socket(self):
        """用**真实**临时文件做候选，避免 patch pathlib.Path.exists 污染全局。"""
        import tempfile
        a = tempfile.NamedTemporaryFile(suffix=".sock", delete=False)
        b = tempfile.NamedTemporaryFile(suffix=".sock", delete=False)
        a.close(); b.close()
        self.addCleanup(lambda: [Path(f.name).unlink(missing_ok=True) for f in (a, b)])
        # ⚠ 2026-12-21 订正(hermetic): 同上, TS_BIN 必须是【存在的】路径,
        #   否则 resolve_socket() 提前返回, 候选探测分支永远走不到(CI ubuntu 上没有 brew CLI)。
        with mock.patch.object(serve_guard, "TS_BIN", sys.executable), \
             mock.patch.object(serve_guard, "SOCKET_CANDIDATES", [a.name, b.name]), \
             mock.patch.object(serve_guard, "_ts",
                               side_effect=lambda s, *args: (0, "{}", "") if s == b.name else (1, "", "")):
            sock, _ = serve_guard.resolve_socket()
        self.assertEqual(sock, b.name)


if __name__ == "__main__":
    unittest.main()
