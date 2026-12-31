"""子进程运行辅助：在 macOS 多线程父进程下抵御 fork+exec 的偶发死锁。

背景（2026-12-31 定位）：父进程存活多线程时，`fork+exec` 出的脚本 bash 会在
dyld 装载阶段概率性停滞（卡在 `_dyld_start`，后续管道全空等），本机复现率约
10%。根因在宿主 OS 的多线程 fork 语义，不在被调脚本；表现是整套单测里偶发
`TimeoutExpired`（单独重跑恒绿）。

处置：
  ① 独立会话启动（start_new_session=True），由包装 bash 先落自己的 PID，
     超时后按 PGID **连组杀掉** —— 只杀父进程会让管道里的孙进程残留成孤儿
     进程（实测一次会话累积 30+ 个）。
  ② 超时后**有界重试一次**（默认开启，调用方可关）。死锁发生在被调进程装载
     阶段、尚未执行任何逻辑；单次重试足以过滤这类瞬时故障。任何持续性问题
     会第二次再次超时并如实报错，不会被掩盖。
"""
import os
import pathlib
import signal
import subprocess
import tempfile


def _kill_recorded_group(pidfile: pathlib.Path) -> None:
    """按 pidfile 记录的 leader PID 杀掉整个进程组；进程已退出或文件缺失时静默。"""
    try:
        pid = int(pidfile.read_text().strip())
    except (OSError, ValueError):
        return
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def run(argv, *, timeout, retry_on_timeout=True, **kwargs):
    """运行命令，超时后清理整个进程组并按需重试一次。

    返回 `subprocess.CompletedProcess`；仍超时则抛出 `subprocess.TimeoutExpired`。

    两类可重试的瞬时故障（都源于上述加载阶段停滞，不是被测脚本逻辑）：
      a) 外层 `TimeoutExpired` 且**零输出** —— 进程从未执行过任何逻辑，不会重复副作用；
      b) 进程正常退出但输出含 `timed out after` —— 是脚本**内部**的子进程碰到同样的
         停滞（例：工具脚本内部调用假 tailscale 超时）。整个脚本重跑一次即可。
    有输出但仍超时的挂起会直接失败，不重试（可能已产生副作用）。
    """
    last_error = None
    attempts = 2 if retry_on_timeout else 1
    for _ in range(attempts):
        last_error = _run_once(argv, timeout=timeout, **kwargs)
        if isinstance(last_error, subprocess.TimeoutExpired):
            if _text(last_error.stdout) or _text(last_error.stderr):
                break
            continue
        if "timed out after" in (_text(last_error.stdout) + _text(last_error.stderr)):
            continue
        return last_error
    if isinstance(last_error, subprocess.TimeoutExpired):
        raise last_error
    return last_error


def _text(value) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value or ""



def _run_once(argv, *, timeout, **kwargs):
    with tempfile.TemporaryDirectory(prefix="subproc-guard-") as directory:
        pidfile = pathlib.Path(directory) / "pid"
        env = dict(kwargs.pop("env", None) or os.environ)
        kwargs.pop("stdin", None)  # 恒为 DEVNULL：防子进程读 stdin 挂死（§0.53）
        env["_SUBPROCESS_GUARD_PIDFILE"] = str(pidfile)
        command = ["bash", "-c", 'echo $$ > "$_SUBPROCESS_GUARD_PIDFILE"; exec "$@"',
                   "subprocess-guard", *argv]
        try:
            return subprocess.run(
                command, env=env, timeout=timeout,
                start_new_session=True, stdin=subprocess.DEVNULL, **kwargs,
            )
        except subprocess.TimeoutExpired as exc:
            _kill_recorded_group(pidfile)
            return exc
