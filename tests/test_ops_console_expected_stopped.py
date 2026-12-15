"""ops_console 服务健康判定的回归测试。

重点覆盖 "设计停服" 口径：注册表里 `expected = "stopped"` 的服务，
探测失败应呈现 STOPPED_DESIGN（非故障），而不是混进 DOWN 让运维误判。
"""

import io
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import ops_console  # noqa: E402


REGISTRY_TPL = """
schema = 1

[[service]]
name = "stopped-svc"
host = "unit-mac-04"
local_port = 3000
expose = "serve"
protocol = "http"
health_path = "/api/overview"
tier = "T1"
expected = "stopped"

[[service]]
name = "normal-svc"
host = "infer-01"
address = "100.68.80.44"
local_port = 8000
expose = "native"
protocol = "http"
health_path = "/v1/models"
tier = "T1"
"""


class ServiceHealthExpectedStoppedTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False, encoding="utf-8")
        self._tmp.write(REGISTRY_TPL)
        self._tmp.close()
        self._patch_registry = mock.patch.object(
            ops_console, "SERVICE_REGISTRY", Path(self._tmp.name)
        )
        self._patch_registry.start()
        # 统一走本机分支，避免探测地址受 hostname 影响
        self._patch_host = mock.patch.object(ops_console, "_this_host", return_value="")
        self._patch_host.start()

    def tearDown(self):
        self._patch_registry.stop()
        self._patch_host.stop()
        Path(self._tmp.name).unlink(missing_ok=True)

    def _run(self, side_effect):
        with mock.patch.object(ops_console._NO_PROXY, "open", side_effect=side_effect):
            cfg = ops_console._services_health()
        return {i["name"]: i for i in cfg["items"]}

    def test_stopped_service_connection_error_is_not_down(self):
        """连接失败 + expected=stopped ⇒ STOPPED_DESIGN（不是 DOWN）。"""
        items = self._run(urllib.error.URLError("refused"))
        self.assertEqual(items["stopped-svc"]["state"], "STOPPED_DESIGN")
        # 普通服务仍是 DOWN，证明口径只对声明者生效
        self.assertEqual(items["normal-svc"]["state"], "DOWN")

    def test_stopped_service_http_502_is_not_down(self):
        """HTTP 502（serve 在应答、后端不可达）+ expected=stopped ⇒ STOPPED_DESIGN。

        普通服务同形 502 报 UP_DEGRADED, 不是 DOWN —— serve 层在应答, 全黑会说错
        (口径见 tools/ops_console.py 的 502 分支与 tools/ops_selfcheck.py 的
        「UP_DEGRADED 底层诚实、消费面掩盖」注)。控制项要证明的是**口径只对声明者
        生效**: 普通服务不得被报成 STOPPED_DESIGN。
        """
        err = urllib.error.HTTPError(
            "http://x", 502, "Bad Gateway", hdrs=None, fp=io.BytesIO(b"")
        )
        items = self._run(err)
        self.assertEqual(items["stopped-svc"]["state"], "STOPPED_DESIGN")
        self.assertEqual(items["normal-svc"]["state"], "UP_DEGRADED")

    def test_expected_stopped_but_running_is_up(self):
        """expected=stopped 的服务若意外在跑，如实报 UP（不掩盖）。"""
        resp = mock.MagicMock()
        resp.status = 200
        resp.read.return_value = b"{}"
        ctx = mock.MagicMock()
        ctx.__enter__ = mock.Mock(return_value=resp)
        ctx.__exit__ = mock.Mock(return_value=False)
        items = self._run(lambda *a, **k: ctx)
        self.assertEqual(items["stopped-svc"]["state"], "UP")
        self.assertEqual(items["normal-svc"]["state"], "UP")


if __name__ == "__main__":
    unittest.main()
