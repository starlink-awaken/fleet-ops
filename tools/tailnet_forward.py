#!/usr/bin/env python3
"""Tailnet 端口转发器：监听本机 tailnet IPv4 的指定端口，转发到 127.0.0.1 同端口。

背景：
    macOS 上 tailscaled 1.104.5 的 `tailscale serve` 存在启动竞态——
    handler 创建与监听地址（IPv4/IPv6）不一致，导致来自 tailnet 的请求
    稳定返回 404/502（同一配置在 unit-mac-03 上正常）。已排除代理、Host、
    IPv6 字面量、后端健康等因素。

    因此改用最直白的做法：让端口监听在 tailnet IPv4 上，由 Tailscale 自身
    路由。omlx-router 的 4000/9290 一直就是这么做的，实测 tailnet 内可达。

    本脚本不侵入任何应用：应用继续绑 127.0.0.1，这里做一层透明转发。

用法：
    python3 tailnet_forward.py --bind 100.68.80.44 --ports 8000,1234,11434,18080

    --bind 可以省略，省略时自动取 `tailscale ip -4` 的第一个地址。
    tailscaled 尚未启动时会等待重试，不会直接退出。
"""

from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import threading
import time

TAILSCALE = "/opt/homebrew/bin/tailscale"
# 部分机器（brew 版）用自定义 socket，此时 CLI 默认路径连不上 daemon。
TAILSCALE_SOCKET = os.environ.get("TAILSCALE_SOCKET", "")


def _tailscale_cmd() -> list[str]:
    cmd = [TAILSCALE]
    if TAILSCALE_SOCKET:
        cmd.append(f"--socket={TAILSCALE_SOCKET}")
    return cmd


def resolve_tailnet_ipv4() -> str | None:
    try:
        out = subprocess.run(
            _tailscale_cmd() + ["ip", "-4"], capture_output=True, text=True, timeout=5
        )
        if out.returncode == 0:
            for line in out.stdout.splitlines():
                line = line.strip()
                if line.startswith("100."):
                    return line
    except Exception:
        pass
    return None


def pipe(src: socket.socket, dst: socket.socket) -> None:
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except Exception:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except Exception:
            pass


def handle(client: socket.socket, upstream_port: int) -> None:
    try:
        upstream = socket.create_connection(("127.0.0.1", upstream_port), timeout=10)
    except Exception:
        client.close()
        return
    t = threading.Thread(target=pipe, args=(client, upstream), daemon=True)
    t.start()
    pipe(upstream, client)
    t.join(timeout=5)
    for s in (client, upstream):
        try:
            s.close()
        except Exception:
            pass


def serve_port(bind_ip: str, port: int) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((bind_ip, port))
    sock.listen(64)
    while True:
        try:
            client, _ = sock.accept()
        except Exception:
            break
        threading.Thread(target=handle, args=(client, port), daemon=True).start()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bind", default=None, help="tailnet IPv4；省略则自动解析")
    ap.add_argument("--ports", required=True, help="逗号分隔，如 8000,1234,11434")
    args = ap.parse_args()

    ports = [int(p) for p in args.ports.split(",") if p.strip()]
    bind_ip = args.bind

    # tailscaled 可能尚未就绪：等待其分配 IPv4 地址
    for attempt in range(60):
        if not bind_ip:
            bind_ip = resolve_tailnet_ipv4()
        if bind_ip:
            break
        print(f"[forward] tailnet IPv4 尚未就绪，等待重试 ({attempt + 1}/60)", flush=True)
        time.sleep(5)

    if not bind_ip:
        print("[forward] 无法获得 tailnet IPv4，退出", file=sys.stderr)
        return 1

    print(f"[forward] bind={bind_ip} ports={ports} -> 127.0.0.1 同端口", flush=True)
    for p in ports:
        threading.Thread(target=serve_port, args=(bind_ip, p), daemon=True).start()

    # 守护：tailscaled 重启后地址可能变化，若绑定地址消失则退出让 launchd 拉起。
    # ⚠ 退出码必须是**非 0**：LaunchAgent 配的是 KeepAlive{SuccessfulExit:false}
    #   （只在失败时重启）。2026-12-11 实测：return 0 导致 tailscaled 重启后
    #   转发器再也没被拉起，9000 只剩 127.0.0.1 监听、tailnet 侧 000。
    while True:
        time.sleep(30)
        if not resolve_tailnet_ipv4():
            print("[forward] tailnet IPv4 消失，退出等待重启（rc=1 触发 launchd）", flush=True)
            return 1


if __name__ == "__main__":
    sys.exit(main())
