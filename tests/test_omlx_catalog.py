"""omlx-autostart 的**目录式查询**(探活)契约 —— 探活不许加载权重。

背景(2026-12-06, F26 收敛, 实测证据):
  代理此前对**任何** `/:key/v1/*` 都调 ensure() ⇒ 后端没起就真 `omlx serve`
  ⇒ **一个纯探活请求会拉起 24-35 GB 权重**。
  实测 2026-12-06 12:44:44-46: 某次目录扫描在 **3 秒内 touch 了全部 10 个**本地槽位
  ⇒ 常驻守护 13:00:26 按"空闲 942s"回收了其中 5 个 ⇒ 那一次就是 68 GB 扇出
  (实测 68 GB 权重 ≈ 108 GB 实际占用 ⇒ swap 90.7%)。

本测试锁住:
  ① 探活(GET /:key/v1/models)⇒ 200 + 目录形状, **不加载、不写空闲水位线**;
  ② 目录形状与车队既有契约一致(Ollama 的 /v1/models: object=list,
     data[].id/object/created/owned_by)⇒ litellm 对跨节点模型早就在吃这个形状;
  ③ 分流**只窄不宽**: 非目录路径(chat/completions 等)仍走 ensure() ⇒ 会 touch;
  ④ 后端已在跑时, 目录查询转发**真实清单**(而不是合成的那份);
  ⑤ 负控: 把分流判据打掉 ⇒ 本测试必须变红(否则这组断言是假绿)。

⚠ 测试绝不许真的拉起模型: fixture 里 OMLX_LOAD_BUDGET_GB=0 ⇒ 守卫拒一切加载,
  且 fixture 的 CLI 路径不存在 ⇒ 即使判据失效也只会 502/503, 不会拉起权重。
"""
import http.server
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import socket
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

REPO = pathlib.Path(__file__).resolve().parent.parent
AGENT = REPO / "hosts" / "unit-mac-04" / "omlx" / "bin" / "omlx-autostart"

_counter = 0


def _closed_port() -> int:
    """拿一个确定没人监听的端口(绑定后立刻释放)。"""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _make_root(tmp: str, models: dict) -> pathlib.Path:
    root = pathlib.Path(tmp) / "omlx"
    (root / "bin").mkdir(parents=True)
    (root / "conf").mkdir(parents=True)
    (root / "run").mkdir(parents=True)
    (root / "conf" / "models.json").write_text(
        json.dumps({"models": models}), encoding="utf-8")
    return root


def _load_agent(root: pathlib.Path):
    """把代理脚本当模块加载(它的 `if __name__ == "__main__"` 守卫让服务不会起来)。

    ⚠ env 必须在 import **之前**改好: OMLX_ROOT / OMLX_RUN_DIR / OMLX_LOAD_BUDGET_GB
      都是 import 期读的。
    """
    global _counter
    _counter += 1
    env = {
        "OMLX_ROOT": str(root),
        "OMLX_RUN_DIR": str(root / "run"),
        # 守卫: 任何加载都拒 ⇒ 测试里永远拉不起真实权重。
        "OMLX_LOAD_BUDGET_GB": "0",
    }
    with mock.patch.dict(os.environ, env):
        loader = importlib.machinery.SourceFileLoader(
            f"omlx_agent_under_test_{_counter}", str(AGENT))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
    return mod


class _FakeBackend(http.server.BaseHTTPRequestHandler):
    """一个"已经加载的后端": /v1/models 返回自己的清单(用于验证转发分支)。"""

    payload = {"object": "list",
               "data": [{"id": "/Volumes/Model/LMStudio/real/model", "object": "model",
                         "created": 1796536335}]}

    def do_GET(self):
        body = json.dumps(self.payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class _Server:
    """把 handler 挂到回环的临时端口上(不碰 9000)。"""

    def __init__(self, handler):
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def _request(url: str, method: str = "GET"):
    req = urllib.request.Request(url, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


class CatalogProbeTests(unittest.TestCase):
    """探活 ⇒ 只读目录, 不加载、不写空闲水位线。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = _make_root(self._tmp.name, {
            "coding": {"port": _closed_port(), "size_gb": 24, "alias": "coding/current"},
        })
        self.mod = _load_agent(self.root)
        self.srv = _Server(self.mod.H)
        self.addCleanup(self.srv.close)

    def _touched(self, key="coding"):
        return (self.root / "run" / f"last-{key}.ts").exists()

    def test_catalog_probe_returns_200(self):
        status, body = _request(f"http://127.0.0.1:{self.srv.port}/coding/v1/models")
        self.assertEqual(status, 200, body)
        payload = json.loads(body)
        self.assertEqual(payload["object"], "list")
        self.assertEqual(len(payload["data"]), 1)
        self.assertEqual(payload["data"][0]["id"], "coding")
        self.assertEqual(payload["data"][0]["object"], "model")
        self.assertEqual(payload["data"][0]["owned_by"], "omlx")
        self.assertIsInstance(payload["data"][0]["created"], int)

    def test_catalog_probe_does_not_touch_idle_timer(self):
        """探活**不写空闲水位线** ⇒ 探活不会把模型永久钉在常驻。

        ⚠ 这是 2026-12-06 第二个病: 探活推进 last-*.ts ⇒ 空闲回收永远等不到
          ⇒ 模型赖着不走 ⇒ 内存一直被占。
        """
        _request(f"http://127.0.0.1:{self.srv.port}/coding/v1/models")
        self.assertFalse(self._touched(),
                         "探活写了空闲水位线 ⇒ 会把模型钉在常驻")

    def test_catalog_probe_does_not_start_the_backend(self):
        """后端没起时, 探活**不许**把它拉起来。"""
        _request(f"http://127.0.0.1:{self.srv.port}/coding/v1/models")
        port = self.mod.MODELS["coding"]["port"]
        with socket.socket() as s:
            s.settimeout(1)
            self.assertNotEqual(s.connect_ex(("127.0.0.1", port)), 0,
                                "探活把后端拉起来了 ⇒ 一次探活 = 一次权重加载")

    def test_catalog_probe_tolerates_query_string(self):
        status, body = _request(
            f"http://127.0.0.1:{self.srv.port}/coding/v1/models?probe=1")
        self.assertEqual(status, 200, body)

    def test_unknown_key_catalog_is_404(self):
        status, _ = _request(f"http://127.0.0.1:{self.srv.port}/nope/v1/models")
        self.assertEqual(status, 404)

    def test_catalog_shape_matches_the_fleet_ollama_contract(self):
        """形状必须与 Ollama 的 /v1/models 一致(车队内已有先例)。

        ⚠ litellm 对 mini-9b/embed-bge 早就在吃这个契约 ⇒ 本地槽位用同一形状,
          客户端不用分支处理。
        """
        ollama_shape = {"object": "list",
                        "data": [{"id": "gpt-oss:20b", "object": "model",
                                  "created": 1793682666, "owned_by": "library"}]}
        _, body = _request(f"http://127.0.0.1:{self.srv.port}/coding/v1/models")
        mine = json.loads(body)
        self.assertEqual(set(mine), set(ollama_shape))
        self.assertEqual(set(mine["data"][0]), set(ollama_shape["data"][0]))


class CatalogProbeNegotiationTests(unittest.TestCase):
    """分流只窄不宽: 非目录路径仍走 ensure()。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = _make_root(self._tmp.name, {
            "coding": {"port": _closed_port(), "size_gb": 24, "alias": "coding/current"},
        })
        self.mod = _load_agent(self.root)
        self.srv = _Server(self.mod.H)
        self.addCleanup(self.srv.close)

    def test_non_catalog_path_still_goes_through_ensure(self):
        """chat/completions 之类的推理路径**必须**仍然触发加载(否则功能坏了)。

        fixture 预算=0 ⇒ 加载被守卫拒 ⇒ 503;
        但 ensure() 的第一步是 touch() ⇒ 水位线**会**被写 ⇒ 两条路径可区分。
        """
        status, body = _request(
            f"http://127.0.0.1:{self.srv.port}/coding/v1/chat/completions", method="POST")
        self.assertEqual(status, 503, body)
        self.assertTrue((self.root / "run" / "last-coding.ts").exists(),
                        "推理路径没有走 ensure() ⇒ 水位线该写却没写")


class CatalogProbeForwardingTests(unittest.TestCase):
    """后端已经在跑时, 目录查询转发真实清单(而不是合成的那份)。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.backend = _Server(_FakeBackend)
        self.addCleanup(self.backend.close)
        self.root = _make_root(self._tmp.name, {
            "coding": {"port": self.backend.port, "size_gb": 24, "alias": "coding/current"},
        })
        self.mod = _load_agent(self.root)
        self.srv = _Server(self.mod.H)
        self.addCleanup(self.srv.close)

    def test_catalog_probe_forwards_to_loaded_backend(self):
        status, body = _request(f"http://127.0.0.1:{self.srv.port}/coding/v1/models")
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["data"][0]["id"],
                         "/Volumes/Model/LMStudio/real/model",
                         "没有转发真实清单(而是回了合成的那份)")
        self.assertFalse((self.root / "run" / "last-coding.ts").exists(),
                         "转发真实清单也算探活 ⇒ 不该写水位线")


class CatalogProbeNegativeControlTests(unittest.TestCase):
    """负控: 把分流判据打掉, 本组断言必须变红(否则上面那组是假绿)。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = _make_root(self._tmp.name, {
            "coding": {"port": _closed_port(), "size_gb": 24, "alias": "coding/current"},
        })
        self.mod = _load_agent(self.root)
        self.srv = _Server(self.mod.H)
        self.addCleanup(self.srv.close)

    def test_without_the_catalog_branch_the_probe_stops_being_cheap(self):
        """判据失效 ⇒ 探活回落到 ensure() ⇒ 预算守卫拒 ⇒ 503(而不是 200)。"""
        with mock.patch.object(self.mod, "is_catalog_request", return_value=False):
            status, body = _request(f"http://127.0.0.1:{self.srv.port}/coding/v1/models")
        self.assertEqual(status, 503, body)
        self.assertTrue((self.root / "run" / "last-coding.ts").exists(),
                        "判据失效后没走 ensure() ⇒ 负控没咬到东西")


class CatalogProbeStructureTests(unittest.TestCase):
    """结构性断言: 目录分流必须**先于** ensure()。"""

    def test_catalog_branch_precedes_ensure_call(self):
        src = AGENT.read_text(encoding="utf-8")
        proxy = src.split("def _proxy(self, method):", 1)[1]
        i_catalog = proxy.find("is_catalog_request(rest)")
        i_ensure = proxy.find("ensure(key)")
        self.assertNotEqual(i_catalog, -1, "_proxy 里没有目录分流")
        self.assertNotEqual(i_ensure, -1, "_proxy 里没有 ensure() 调用")
        self.assertLess(i_catalog, i_ensure,
                        "目录分流必须在 ensure() **之后**? 不对 —— 必须在前, "
                        "否则探活又会触发加载")

    def test_agent_exposes_catalog_helpers(self):
        src = AGENT.read_text(encoding="utf-8")
        self.assertIn("def is_catalog_request(rest):", src)
        self.assertIn("def catalog_payload(models, key, created):", src)


if __name__ == "__main__":
    unittest.main()
