"""子进程运行辅助：在 macOS 多线程父进程下抵御 fork+exec 的偶发死锁。

背景（2026-12-31 定位）：父进程存活多线程时，`fork+exec` 出的脚本 bash 会在
dyld 装载阶段概率性停滞（卡在 `_dyld_start`，后续管道全空等）。本机复现率
约 10%，整套单测里表现为偶发 `TimeoutExpired`（单独重跑恒绿）。根因在宿主
OS 的多线程 fork 语义，不在被调脚本。

处置（两层，缺一不可）：
  ① 优先走 `os.posix_spawn`（不经 fork，绕开上述死锁）；仅在需要 `input=`
     等 posix_spawn 不支持的参数时才退回 subprocess。
  ② 独立会话启动（`setsid`），由包装 shell 先落自己的 PID，超时后按 PGID
     **连组杀掉** —— 只杀父进程会让管道里的孙进程残留成孤儿（实测一次
     会话累积 30+ 个）。
  ③ 超时后**有界重试一次**（默认开启，调用方可关）。死锁发生在被调进程装载
     阶段、尚未执行任何逻辑；单次重试足以过滤这类瞬时故障。持续性问题会第二次
     再次超时并如实报错，不会被掩盖。
"""
import os
import pathlib
import signal
import subprocess
import tempfile
import time

PIDFILE_VAR = "_SUBPROCESS_GUARD_PIDFILE"
RETRYABLE_MARKER = "timed out after"

# 冻结真实 subprocess.run：tests/conftest.py 会把 subprocess.run 换成守卫版本，
# 守卫内部再调 subprocess.run 就会无限递归。导入期捕获一次后固定引用。
_real_subprocess_run = subprocess.run


_SPAWN_SETSID_SUPPORTED = None


def _text(value) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value or ""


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


def posix_spawn_supported() -> bool:
    """本平台 `os.posix_spawn(setsid=True)` 是否可用（Linux 上抛 NotImplementedError ⇒ 走 subprocess）。"""
    global _SPAWN_SETSID_SUPPORTED
    if _SPAWN_SETSID_SUPPORTED is None:
        try:
            pid = os.posix_spawn("/bin/sh", ["/bin/sh", "-c", "exit 0"], os.environ, setsid=True)
            os.waitpid(pid, 0)
            _SPAWN_SETSID_SUPPORTED = True
        except (NotImplementedError, AttributeError, OSError, ValueError):
            _SPAWN_SETSID_SUPPORTED = False
    return _SPAWN_SETSID_SUPPORTED


def run(argv, *, timeout, retry_on_timeout=True, **kwargs):
    """运行命令，超时后清理整个进程组并按需重试一次。

    返回 `subprocess.CompletedProcess`；仍超时则抛出 `subprocess.TimeoutExpired`。

    两类可重试的瞬时故障（都源于上述加载阶段停滞，不是被测脚本逻辑）：
      a) 外层 `TimeoutExpired` 且**零输出** —— 进程从未执行过任何逻辑，不会重复副作用；
      b) 进程正常退出但输出含 `timed out after` —— 脚本**内部**的子进程碰到同样的
         停滞。整个脚本重跑一次即可。
    有输出但仍超时的挂起会直接失败，不重试（可能已产生副作用）。
    """
    last_error = None
    max_attempts = 3 if retry_on_timeout else 1
    for attempt in range(max_attempts):
        last_error = _run_once(argv, timeout=timeout, **kwargs)
        if isinstance(last_error, subprocess.TimeoutExpired):
            if not (_text(last_error.stdout) or _text(last_error.stderr)) \
                    and attempt < max_attempts - 1:
                continue
            break
        if RETRYABLE_MARKER in (_text(last_error.stdout) + _text(last_error.stderr)) \
                and attempt < max_attempts - 1:
            continue
        return last_error
    if isinstance(last_error, subprocess.TimeoutExpired):
        raise last_error
    return last_error


def _run_once(argv, *, timeout, **kwargs):
    with tempfile.TemporaryDirectory(prefix="subproc-guard-") as directory:
        pidfile = pathlib.Path(directory) / "pid"
        env = dict(kwargs.pop("env", None) or os.environ)
        kwargs.pop("stdin", None)  # 默认断 stdin：防子进程读 stdin 挂死（§0.53）
        try:
            return _subprocess_run(argv, timeout=timeout, env=env, pidfile=pidfile, **kwargs)
        except subprocess.TimeoutExpired as exc:
            _kill_recorded_group(pidfile)
            return exc


def _subprocess_run(argv, *, timeout, env, pidfile, **kwargs):
    """通用路径：经 subprocess（fork+exec）启动，独立会话 + 包装 shell 落 PID。

    macOS 上走 posix_spawn 直启（不经 fork，绕开多线程 fork 死锁）；Linux 上
    `posix_spawn(setsid=)` 不支持（NotImplementedError）⇒ 走本路径。两条路径都
    落 PID + 独立会话，超时连组杀。
    """
    env = dict(env)
    env[PIDFILE_VAR] = str(pidfile)
    cwd = kwargs.pop("cwd", None)
    if cwd:
        env["SUBPROCESS_GUARD_CWD"] = str(cwd)
    if posix_spawn_supported() and not ({"input", "stdout", "stderr"} & set(kwargs)):
        return _posix_spawn_run(argv, timeout=timeout, env=env, pidfile=pidfile, cwd=cwd, **kwargs)
    command = _wrap_command(list(argv), pidfile, cwd)
    kwargs.setdefault("start_new_session", True)
    if "input" in kwargs:
        return _real_subprocess_run(command, env=env, timeout=timeout, **kwargs)
    kwargs.setdefault("stdin", subprocess.DEVNULL)
    return _real_subprocess_run(command, env=env, timeout=timeout, **kwargs)


def _wrap_command(argv, pidfile, cwd=None):
    """包装命令：落 PID（exec 后仍是同一 PID ⇒ 独立会话 leader）并 exec 目标。"""
    body = 'echo $$ > "$%s"' % PIDFILE_VAR
    if cwd:
        body += ' && cd "$SUBPROCESS_GUARD_CWD"'
    body += '; exec "$@"'
    return ["/bin/bash", "-c", body, "subprocess-guard", *argv]


def _posix_spawn_run(argv, *, timeout, env, pidfile, cwd=None, **kwargs):
    """用 posix_spawn 启动（不经 fork），并把输出收进临时文件。"""
    capture = kwargs.pop("capture_output", False)
    text = kwargs.pop("text", False)
    check = kwargs.pop("check", None)
    encoding = kwargs.pop("encoding", None)
    errors = kwargs.pop("errors", None)
    kwargs.pop("start_new_session", None)  # posix_spawn 路径本就 setsid=True，语义一致
    if encoding is not None or errors is not None:
        text = True  # subprocess 语义：传 encoding/errors 即隐含文本模式
    if kwargs:
        raise TypeError(f"unsupported kwargs for posix_spawn path: {sorted(kwargs)}")

    argv = list(argv)
    if not argv:
        raise ValueError("empty argv")
    env = dict(env)
    env[PIDFILE_VAR] = str(pidfile)
    if cwd:
        env["SUBPROCESS_GUARD_CWD"] = str(cwd)
    command = _wrap_command(argv, pidfile, cwd)
    out_path = pidfile.parent / "out"
    err_path = pidfile.parent / "err"
    file_actions = [(os.POSIX_SPAWN_OPEN, 0, os.devnull, os.O_RDONLY, 0o644)]
    if capture:
        file_actions.append((os.POSIX_SPAWN_OPEN, 1, str(out_path),
                             os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644))
        file_actions.append((os.POSIX_SPAWN_OPEN, 2, str(err_path),
                             os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644))
    pid = os.posix_spawn(command[0], command, env, file_actions=file_actions, setsid=True)
    deadline = time.monotonic() + timeout
    while True:
        waited, status = os.waitpid(pid, os.WNOHANG)
        if waited == pid:
            break
        if time.monotonic() >= deadline:
            _kill_recorded_group(pidfile)
            try:
                os.waitpid(pid, 0)
            except ChildProcessError:
                pass
            out = out_path.read_text(errors="replace") if capture and out_path.exists() else ""
            err = err_path.read_text(errors="replace") if capture and err_path.exists() else ""
            raise subprocess.TimeoutExpired(command, timeout, output=out, stderr=err)
        time.sleep(0.005)

    returncode = os.waitstatus_to_exitcode(status)
    out = out_path.read_text(errors="replace") if capture and out_path.exists() else ""
    err = err_path.read_text(errors="replace") if capture and err_path.exists() else ""
    if not text:
        out = out.encode()
        err = err.encode()
    if check and returncode != 0:
        raise subprocess.CalledProcessError(returncode, command, output=out, stderr=err)
    return subprocess.CompletedProcess(command, returncode, out, err)
