"""统一解析 tailscale CLI 与 tailscaled socket。

运行环境同时包含 Homebrew macOS、systemd Linux、旧版 macOS daemon。
调用方不应依赖交互式 shell alias，也不应把某一台机器的 socket 写死。
"""
from __future__ import annotations

import os
import shutil
import stat
from collections.abc import Sequence
from pathlib import Path

TAILSCALE_BIN_CANDIDATES: tuple[str, ...] = (
    "/opt/homebrew/bin/tailscale",
    "/usr/bin/tailscale",
    "/usr/local/bin/tailscale",
    "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
)

TAILSCALE_SOCKET_CANDIDATES: tuple[str, ...] = (
    "/var/run/tailscale.brew.sock",
    "/run/tailscale/tailscaled.sock",
    "/var/run/tailscaled/tailscaled.sock",
    "/var/run/tailscaled.socket",
    "/var/run/tailscale/tailscaled.sock",
)


def resolve_tailscale_bin() -> str | None:
    """返回可执行的真实 CLI；显式环境变量优先，之后才扫描固定路径/PATH。"""
    explicit = os.environ.get("TAILSCALE_BIN", "").strip()
    if explicit:
        return explicit
    for candidate in TAILSCALE_BIN_CANDIDATES:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return shutil.which("tailscale")


def resolve_tailscale_socket() -> str | None:
    """返回真实存在的 daemon socket；没有可确认的 socket 时返回 None。"""
    explicit = os.environ.get("TAILSCALE_SOCKET", "").strip()
    if explicit:
        return explicit
    for candidate in TAILSCALE_SOCKET_CANDIDATES:
        try:
            if stat.S_ISSOCK(Path(candidate).stat().st_mode):
                return candidate
        except OSError:
            continue
    return None


def _binary_embeds_socket(binary: str) -> bool:
    """识别会自行追加 --socket 的 shell wrapper，避免重复传参。"""
    try:
        path = Path(binary)
        if not stat.S_ISREG(path.stat().st_mode):
            return False
        prefix = path.read_bytes()[:64 * 1024]
    except OSError:
        return False
    if b"\x00" in prefix:
        return False
    return b"--socket" in prefix


def tailscale_command(*args: str, require_binary: bool = True) -> list[str]:
    """构造一次 tailscale 调用；socket 存在时显式传入，避免依赖 alias/default。"""
    binary = resolve_tailscale_bin()
    if not binary:
        if require_binary:
            raise FileNotFoundError("tailscale CLI 不存在或不在 PATH")
        return []
    command = [binary]
    socket = resolve_tailscale_socket()
    if socket and not _binary_embeds_socket(binary):
        command.append(f"--socket={socket}")
    command.extend(args)
    return command


__all__: Sequence[str] = (
    "TAILSCALE_BIN_CANDIDATES",
    "TAILSCALE_SOCKET_CANDIDATES",
    "resolve_tailscale_bin",
    "resolve_tailscale_socket",
    "tailscale_command",
)
