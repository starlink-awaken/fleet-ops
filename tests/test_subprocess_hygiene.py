"""单测不许能把整轮跑**挂死**(2026-12-10, 台账 §0.53)。

⚠ 实测事故(本地, 交互式跑):
  `tests/test_lmstudio_resident_guard.py` 用 `subprocess.run([...], capture_output=True)`
  跑守护脚本 ⇒ ⇒ 子进程**继承了父进程的 stdin**(终端)⇒ ⇒ 守护脚本某条路径去读 stdin
  ⇒ ⇒ **永久阻塞** ⇒ ⇒ 整轮单测挂死(实测: 进程 6 分钟只用了 1.35 秒 CPU, 栈停在
  `poll()` 等子进程)⇒ ⇒ 而 **CI 里 stdin 是 /dev/null ⇒ ⇒ CI 从来看不见这个坑**。

⇒ ⇒ 契约: **跑东西的 subprocess 调用必须有 timeout** ⇒ ⇒ 断了 stdin 就更不会读。
  (纯语法检查 `sh -n` 不执行脚本 ⇒ ⇒ 不要求 timeout。)

⚠ 存量: 还有一批文件没加固 ⇒ ⇒ 但它们**在并发会话的文件范围**里 ⇒ ⇒ 本轮不碰
  (撞车风险)⇒ ⇒ 于是列成**显式白名单 + 计数**⇒ ⇒ 债务可见, 不装作没有。
  ⇒ ⇒ 谁把某个文件加固了, 就把它从白名单里划掉 ⇒ ⇒ 白名单只减不增。
"""
import ast
import unittest
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TESTS = REPO / "tests"

# ⚠ 存量白名单: 文件 → 仍缺 timeout 的调用数。
#   理由: 并发会话的文件范围(本轮不碰, 避免撞车)⇒ ⇒ 逐条记在台账 §0.53 的遗留项里。
#   ⚠ 只减不增: 新增文件必须自己加固, 否则本契约会红。
ALLOWLIST = {
    "test_fanout_watch.py": 1,
    "test_inventory.py": 2,
    "test_macos_hardening_scripts.py": 4,
    "test_no_secrets.py": 1,
    "test_observation_jobs.py": 1,
    "test_omlx_service_stack.py": 1,
    "test_ops_hub_cron.py": 1,
    "test_resident_conf_policy.py": 1,
    "test_service_event_notify.py": 1,
    "test_volume_resolve.py": 2,
    "test_vps_observer_material.py": 1,
    "test_world_observatory_agy.py": 1,
}


def _is_subprocess_call(node: ast.AST) -> bool:
    """只认 `subprocess.run/Popen/...` ⇒ ⇒ 别把同名方法(如 `run.run()`)算进来。"""
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("run", "Popen", "check_output", "check_call")):
        return False
    owner = node.func.value
    return isinstance(owner, ast.Name) and owner.id == "subprocess"


def _is_syntax_only(node: ast.AST) -> bool:
    """`sh -n` 只查语法、不执行 ⇒ ⇒ 不需要 timeout。"""
    return any(isinstance(a, ast.Constant) and a.value == "-n" for a in ast.walk(node))


def missing_timeout_calls(path: Path) -> list[int]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError:
        return []
    out = []
    for node in ast.walk(tree):
        if not _is_subprocess_call(node):
            continue
        if any(k.arg == "timeout" for k in node.keywords):
            continue
        if _is_syntax_only(node):
            continue
        out.append(node.lineno)
    return out


class SubprocessCallsMustHaveTimeout(unittest.TestCase):
    def test_no_unexpected_file_without_timeout(self):
        offenders = {}
        for p in sorted(TESTS.glob("*.py")):
            lines = missing_timeout_calls(p)
            if lines:
                offenders[p.name] = len(lines)
        unexpected = {k: v for k, v in offenders.items() if k not in ALLOWLIST}
        self.assertEqual(
            unexpected, {},
            "这些测试文件里的 subprocess 调用没有 timeout ⇒ ⇒ 一旦子进程卡住, "
            "整轮单测会**永久挂死**(§0.53)⇒ ⇒ 请补 timeout=… 与 stdin=subprocess.DEVNULL")

    def test_allowlist_is_exact(self):
        """⚠ 白名单不许漂: 某文件加固了 ⇒ ⇒ 就要从白名单划掉(债务只减不增)。"""
        actual = {}
        for p in sorted(TESTS.glob("*.py")):
            lines = missing_timeout_calls(p)
            if lines:
                actual[p.name] = len(lines)
        self.assertEqual(actual, ALLOWLIST,
                         "白名单与实况不符 ⇒ ⇒ 有文件已加固(请从白名单划掉)"
                         "或又新增了缺 timeout 的调用(请补上)")

    def test_allowlist_entries_are_not_stale(self):
        """白名单里不许有 0 ⇒⇒ 计数的文件必须还在缺 timeout(否则说明统计口径漂了)。"""
        for name, count in ALLOWLIST.items():
            with self.subTest(name=name):
                self.assertGreater(count, 0, "白名单里的计数必须为正")

    def test_own_area_is_hardened(self):
        """⚠ 本轮亲手碰过的这几块: 一律不许再有缺 timeout 的调用。"""
        mine = [
            "test_lmstudio_resident_guard.py",
            "test_station_gateway_observer.py",
            "test_station_gateway_criterion.py",
            "test_station_gateway_rehearsal.py",
            "test_station_gateway_alarm.py",
            "test_station_gateway_observer_liveness.py",
            "test_sync_inventory_gate.py",
        ]
        for name in mine:
            with self.subTest(name=name):
                path = TESTS / name
                self.assertTrue(path.exists(), f"{name} 不存在")
                self.assertEqual(missing_timeout_calls(path), [],
                                 f"{name} 里的 subprocess 调用缺 timeout ⇒ ⇒ 会挂死整轮单测")

    def test_counter_is_sane(self):
        """白名单计数与实际扫描一致(防口径漂)。"""
        counts = Counter()
        for p in TESTS.glob("*.py"):
            counts[p.name] = len(missing_timeout_calls(p))
        for name, expected in ALLOWLIST.items():
            with self.subTest(name=name):
                self.assertEqual(counts[name], expected)


if __name__ == "__main__":
    unittest.main()
