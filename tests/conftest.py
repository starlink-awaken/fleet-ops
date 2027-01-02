"""子进程运行守卫：在测试进程启动时统一拦截 subprocess.run。

由 conftest.py 在 pytest/unittest discovery 时自动加载，使全仓所有
测试自动获得 fork+exec 死锁防护（见 _run_guard 说明），无需逐文件
改造 86 个 test 文件。

由 conftest.py 在进程启动时先捕获“真实的 subprocess.run”，再安装守卫；
任何后续 mock.patch.object(subprocess, "run", ...) 仍会覆盖本守卫，那是
被测代码的明确选择。
"""
import os
import subprocess as _subprocess_module
import sys

_real_run = _subprocess_module.run

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _run_guard  # noqa: E402


def _guarded_run(argv, *args, **kwargs):
    if isinstance(argv, str):
        argv = [argv]
    timeout = kwargs.pop("timeout", 60)
    if timeout is None:  # 显式无超时：归一为默认 60s，守卫超时语义不被绕过
        timeout = 60
    return _run_guard.run(argv, timeout=timeout, **kwargs)


_subprocess_module.run = _guarded_run
