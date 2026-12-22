"""测试依赖的前置检查 —— 缺依赖时给出**可操作**的提示，而不是伪装成代码错误。

## 为什么需要
`tests/test_world_observatory_agy.py` 与 `tests/test_federated_config_projection.py`
是 pytest 风格。当解释器里没有 pytest 时，`unittest discover` 会把它们报成：

    ERROR: test_world_observatory_agy (unittest.loader._FailedTest...)
    ModuleNotFoundError: No module named 'pytest'

这个 `ERROR` 看起来像**代码坏了**，实际只是**环境缺包**。2026-12-17 实测：
同一批测试在 venv 里跑是 **29 passed**。

⇒ 本模块把这个歧义显式化：缺包时给出安装命令。

## 设计
- 缺依赖 **不 fail**（否则在没网的机器上整套测试都挂）
- 而是 `skip` 并打印怎么装
- 依赖清单来自 requirements-dev.txt（唯一声明处）
"""
from __future__ import annotations

import importlib
import unittest


class TestDependencies(unittest.TestCase):
    def test_pytest_available_for_pytest_style_tests(self):
        """pytest 风格的测试模块需要 pytest。缺则明确说明怎么装。"""
        try:
            importlib.import_module("pytest")
        except ModuleNotFoundError:
            self.skipTest(
                "缺 pytest ⇒ tests/test_world_observatory_agy.py 与 "
                "tests/test_federated_config_projection.py 会报 _FailedTest"
                "（那是**环境**问题，不是代码错误）。"
                "装法：python3.13 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt"
            )

    def test_pyyaml_available(self):
        """world_observatory 读 YAML 配置，需要 pyyaml。"""
        try:
            importlib.import_module("yaml")
        except ModuleNotFoundError:
            self.skipTest(
                "缺 pyyaml ⇒ 部分 world_observatory 测试会失败。"
                "装法：pip install -r requirements-dev.txt"
            )


if __name__ == "__main__":
    unittest.main()
