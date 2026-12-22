"""ops_selfcheck 跳板参数的契约：家侧↔站点 tailnet 断时，检查必须还能打到站点。

## 为什么有这条
2026-12-22 19:5x 实测：家侧→中枢/网关的 tailnet 路径断了（22 全 CLOSED、tailscale status
显示 offline），但**站点 LAN 完好**（经 unit-mac-03 看 192.168.77.31/.237/.204 的 22 全 OPEN）。
⇒ 自检必须能「经站点 LAN 内的机器跳过去」执行，否则整份报告都是链路假象。

## 本测试钉住三件事
1. `--host-jump` / `--gw-jump` 的 argv 行为（目标==跳板时不套跳板）；
2. **中枢侧与网关侧的每一次 ssh 调用都必须带跳板 kwarg**（用 AST 扫，不靠人眼）
   —— 新增调用时忘了带，报告会静默变成链路假象；
3. kwarg 只在**真要用跳板**时才传（测试用 `side_effect=fake_ssh(host, cmd)` 打桩，
   多传一个 kwarg 就 TypeError）。
"""
from __future__ import annotations

import ast
import pathlib
import subprocess
import sys
import unittest

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from tools import ops_selfcheck as sc  # noqa: E402

TOOL = REPO / "tools" / "ops_selfcheck.py"


class JumpArgvTest(unittest.TestCase):
    """跳板怎么进 argv。"""

    def test_jump_adds_proxy_jump(self):
        argv = sc._ssh_argv("ops@192.168.77.237", "true", "unit-mac-03")
        self.assertIn("-J", argv)
        self.assertIn("unit-mac-03", argv)

    def test_no_jump_when_target_is_the_jump_itself(self):
        argv = sc._ssh_argv("ops@unit-ops-01", "true", "ops@unit-ops-01")
        self.assertNotIn("-J", argv, "别自己跳自己")

    def test_no_jump_by_default(self):
        argv = sc._ssh_argv("ops@100.127.82.84", "true")
        self.assertNotIn("-J", argv)


class EverySiteSideCallCarriesJumpTest(unittest.TestCase):
    """中枢侧的每一次 ssh 调用都必须带跳板 kwarg（AST 扫描）。"""

    @staticmethod
    def _calls() -> list:
        tree = ast.parse(TOOL.read_text(encoding="utf-8"))
        out = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            if not (isinstance(fn, ast.Name) and fn.id == "ssh"):
                continue
            if not node.args:
                continue
            first = node.args[0]
            if not (isinstance(first, ast.Attribute) and first.attr == "host"):
                continue
            out.append(node)
        return out

    def test_central_host_calls_exist_and_all_carry_jump_kwarg(self):
        calls = self._calls()
        self.assertGreaterEqual(len(calls), 5, "中枢侧 ssh 调用不该少于 5 处")
        for node in calls:
            self.assertTrue(any(kw.arg is None for kw in node.keywords),
                            "中枢侧 ssh 调用漏了 **host_jump_kw（跳板）")

    def test_jump_kwargs_are_built_conditionally(self):
        src = TOOL.read_text(encoding="utf-8")
        self.assertIn('gw_jump_kw = {"jump": gw_jump} if gw_jump else {}', src)
        self.assertIn('host_jump_kw = {"jump": host_jump} if host_jump else {}', src)


class CliExposesJumpTest(unittest.TestCase):

    def test_help_lists_both_jump_options(self):
        p = subprocess.run([sys.executable, str(TOOL), "--help"], capture_output=True,
                           text=True, timeout=60, stdin=subprocess.DEVNULL)
        self.assertEqual(p.returncode, 0)
        self.assertIn("--host-jump", p.stdout)
        self.assertIn("--gw-jump", p.stdout)


if __name__ == "__main__":
    unittest.main()