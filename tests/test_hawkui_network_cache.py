"""面板现场层(网络设施层)缓存的两条不变量 —— 2026-12-04 实测回归。

背景: 现场层采一次要 20~25s(4 次 SSH 到采集中枢 + 一次已知网段批量 ping)。
这条慢路径曾经被放进 HTTP 请求里, /api/domains 实测偶发 25.2s, 整页等半天;
上一轮改成"后台预热 + 请求只读缓存"。这次补两个容易再犯的坑:

  1. 请求路径绝不现采 —— h_domains / h_network 里不允许出现 `await fetch_network`。
     缓存空时明说"尚未采集"(cached_layer 的既有契约), 绝不用一个 25s 的等待
     去换一个可能马上就被后台刷新的首屏。
  2. 单飞 —— 现场层采集全局只允许一个在跑。请求路径与后台预热循环共用
     ensure_network_layer() 这一个入口, 谁先到谁跑, 后到的复用同一个在途任务。
     否则刚重启时"预热在跑 + 请求又触发一轮"会并发叠两轮 SSH 打中枢, 互相拖慢。

本文件走 AST 静态合同(与 test_hawkui_ui_contract.py 同风格): 仓库 CI 用
`uv run --python 3.12 python -m unittest discover -s tests` 跑, 只保证有标准库
—— aiohttp 只装在 hawkui 子项目自己的 venv 里, 不能在测试里 import hawkui.server。
运行时证据另由面板自身的 curl 计时给出(冷启后 /api/domains 必须 <1s)。
"""
import ast
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SERVER_PY = ROOT / 'hawkui' / 'server.py'


def server_tree():
    return ast.parse(SERVER_PY.read_text(encoding='utf-8'))


def func_defs(tree):
    out = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.setdefault(node.name, node)
    return out


def called_names(node):
    """函数体内被调用的名字(去属性名, 如 fetch_network(...) → 'fetch_network')。"""
    out = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            f = sub.func
            if isinstance(f, ast.Name):
                out.add(f.id)
            elif isinstance(f, ast.Attribute):
                out.add(f.attr)
    return out


def awaited_names(node):
    """函数体内被 await 的表达式里出现的被调函数名。"""
    out = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Await) and isinstance(sub.value, ast.Call):
            f = sub.value.func
            if isinstance(f, ast.Name):
                out.add(f.id)
            elif isinstance(f, ast.Attribute):
                out.add(f.attr)
    return out


def has_attribute_call(node, attr):
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) \
                and sub.func.attr == attr:
            return True
    return False


class RequestPathNeverFetches(unittest.TestCase):
    """第 1 条: 请求路径不现采。"""

    def setUp(self):
        self.funcs = func_defs(server_tree())

    def test_handlers_exist(self):
        for name in ('h_domains', 'h_network', 'ensure_network_layer',
                     'observation_warm_loop'):
            self.assertIn(name, self.funcs, f'server.py 缺少 {name}')

    def test_handlers_never_await_fetch_network(self):
        for name in ('h_domains', 'h_network'):
            with self.subTest(handler=name):
                awaited = awaited_names(self.funcs[name])
                self.assertNotIn('fetch_network', awaited,
                                 f'{name} 在请求路径里 await 了 fetch_network —— '
                                 f'现场层采集要 20~25s, 会把整页拖成白屏')

    def test_handlers_use_non_blocking_kick(self):
        for name in ('h_domains', 'h_network'):
            with self.subTest(handler=name):
                self.assertIn('ensure_network_layer', called_names(self.funcs[name]),
                              f'{name} 缓存空时应走 ensure_network_layer() 兜底触发采集')

    def test_warm_loop_shares_single_flight_entry(self):
        warm = self.funcs['observation_warm_loop']
        self.assertIn('ensure_network_layer', called_names(warm),
                      '预热循环必须走同一个入口, 否则会叠第二轮采集')
        self.assertNotIn('fetch_network', awaited_names(warm),
                         '预热循环不应直接 await fetch_network —— '
                         '要经 ensure_network_layer 复用同一个在途任务')

    def test_ensure_is_not_awaiting(self):
        """ensure_network_layer 必须立即返回: 里面有 await 就会被请求路径等到。"""
        ensure = self.funcs['ensure_network_layer']
        self.assertEqual(awaited_names(ensure), set(),
                         'ensure_network_layer 里不允许出现 await')
        self.assertTrue(has_attribute_call(ensure, 'create_task'),
                        'ensure_network_layer 应当把采集丢进后台任务')
        self.assertTrue(has_attribute_call(ensure, 'done'),
                        'ensure_network_layer 应当检查在途任务是否已结束(单飞判据)')


if __name__ == '__main__':
    unittest.main()
