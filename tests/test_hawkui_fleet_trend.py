"""全舰队趋势聚合的离线合同；只读断言确保不写状态文件。"""
import ast
import json
import math
import tempfile
import time
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def server_functions(*names, **bindings):
    """抽取 server.py 里的指定函数（及其依赖的模块级常量）并离线执行。

    常量一并抽取，保证合同测试用的是 server.py 真实值而不是测试里的副本。
    """
    tree = ast.parse((ROOT / 'hawkui/server.py').read_text())
    functions = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names]
    assert len(functions) == len(names)
    env = dict(time=time, json=json, math=math)
    env.update(bindings)
    # 常量逐个执行：与本测试无关的常量（依赖 Path 等）失败即跳过，
    # 但凡与被测函数相关的常量仍会用 server.py 的真实值。
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        try:
            exec(compile(ast.Module(body=[node], type_ignores=[]), 'hawkui/server.py', 'exec'), env)
        except Exception:
            continue
    exec(compile(ast.Module(body=functions, type_ignores=[]), 'hawkui/server.py', 'exec'), env)
    return env


RECORDS = [
    {"ts": 1000, "a": {"cpu_used_pct": 10.0, "mem_used_pct": 50.0},
     "b": {"cpu_used_pct": 30.0, "mem_used_pct": 60.0}},
    {"ts": 1001, "a": {"cpu_used_pct": 20.0, "mem_used_pct": None},
     "b": {"cpu_used_pct": 40.0, "mem_used_pct": 70.0}},
]


class FleetTrend(unittest.TestCase):
    def build(self, records):
        env = server_functions('_percentile', 'build_fleet_trend', read_history=lambda hours: records)
        return env['build_fleet_trend'](hours=24)

    def test_percentile_interpolates(self):
        env = server_functions('_percentile')
        p = env['_percentile']
        self.assertIsNone(p([], 0.5))
        self.assertEqual(p([5.0], 0.95), 5.0)
        self.assertAlmostEqual(p([0.0, 10.0], 0.5), 5.0)
        self.assertAlmostEqual(p([0.0, 10.0], 0.95), 9.5)

    def test_aggregates_p50_p95_max_and_skips_missing(self):
        trend = self.build(RECORDS)
        self.assertEqual(trend["ts"], [1000, 1001])
        self.assertEqual(trend["cpu_used_pct"]["p50"], [20.0, 30.0])
        self.assertEqual(trend["cpu_used_pct"]["p95"], [29.0, 39.0])
        self.assertEqual(trend["cpu_used_pct"]["max"], [30.0, 40.0])
        # a 的 mem_used_pct 缺值 → 该时刻只算 b
        self.assertEqual(trend["mem_used_pct"]["p50"], [55.0, 70.0])
        self.assertEqual(trend["sampled"], [2, 2])

    def test_reports_unavailable_metrics(self):
        """磁盘自 2026-12-04 起进历史(metrics.toml history=true)⇒ 不再算"不可用"。

        仍然没有序列的指标必须显式声明出来, 否则前端会画出一条永远是空的曲线。
        """
        trend = self.build(RECORDS)
        self.assertNotIn("disk_used_pct", trend["unavailable_metrics"])
        self.assertIn("net_tx_kbps", trend["unavailable_metrics"])

    def test_worst_records_host_and_timestamp(self):
        trend = self.build(RECORDS)
        self.assertEqual(trend["worst"]["cpu_used_pct"]["id"], "b")
        self.assertEqual(trend["worst"]["cpu_used_pct"]["value"], 40.0)
        self.assertEqual(trend["worst"]["cpu_used_pct"]["ts"], 1001)

    def test_empty_window_returns_empty_series(self):
        trend = self.build([])
        self.assertEqual(trend["ts"], [])
        self.assertEqual(trend["cpu_used_pct"]["p50"], [])

    def test_build_is_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp) / "history.jsonl"
            sample.write_text(json.dumps(RECORDS[0]) + "\n")
            before = (sample.stat().st_mtime_ns, sample.stat().st_size)
            env = server_functions('_percentile', 'build_fleet_trend',
                                   read_history=lambda hours: [json.loads(sample.read_text())])
            env['build_fleet_trend'](hours=24)
            after = (sample.stat().st_mtime_ns, sample.stat().st_size)
            self.assertEqual(before, after)


if __name__ == '__main__':
    unittest.main()
