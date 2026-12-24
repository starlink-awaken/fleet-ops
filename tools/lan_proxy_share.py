#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""LAN 代理共享：把本机 Clash(127.0.0.1:7890) 转发到 lab 网段，供 u02/u04 等节点出网。

约束：
1. 只绑定指定 LAN IP（默认 `auto` = 本机当前 LAN 地址），绝不 0.0.0.0；
2. 只接受白名单来源（默认 = 绑定地址所在 /24 + 127.0.0.0/8），避免成为开放代理；
3. 上行连 127.0.0.1:7890（Clash），失败即关闭该连接，不影响其它客户端。

⚠⚠ 2026-12-24 修（根因 = 写死的旧网段地址）:
  此前 `--bind` 与白名单都写死 `192.168.77.2` / `192.168.77.0/24` ⇒
  本机换网段后（实测现为 LAN 192.168.31.202 / tailnet 100.68.80.44）绑不上 ⇒
  launchd KeepAlive 每轮 exit 1 ⇒ 累计失败 7205 次（thrash），服务一直没起来。
  ⇒ 改 `--bind auto`：**每次启动重新解析**本机当前地址（沿用 local-ops
    `bin/ollama-server-launch.sh` 2026-12-10 的同款修法「每轮重解析」）;
    绑失败再解析一次重试; 白名单跟随绑定地址所在 /24（可用 --allow-cidr 钉死）。
  ⚠ 本文件 2026-12-24 从 `~/.local/bin` 收编入库（此前只存在于 `~/.local/bin`，
    丢失即断这条出网链路）—— 同 local-ops ollama 启动器的教训。
"""
from __future__ import annotations

import argparse
import ipaddress
import os
import shutil
import socket
import subprocess
import threading
from pathlib import Path

BIND_HOST = "auto"
BIND_PORT = 7890
UP_HOST = "127.0.0.1"
UP_PORT = 7890


def _default_route_ip() -> str:
    """本机对外地址（默认路由源地址）—— UDP connect 技巧，不真发包。"""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    except OSError:
        return ""
    try:
        sock.settimeout(1.0)
        sock.connect(("1.1.1.1", 80))
        return str(sock.getsockname()[0])
    except OSError:
        return ""
    finally:
        sock.close()


def _tailscale_ip() -> str:
    """本机 Tailscale 地址（无 tailscale CLI ⇒ 空串）。"""
    candidates = [
        shutil.which("tailscale"),
        str(Path.home() / ".local/bin/tailscale"),
        "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
    ]
    for candidate in candidates:
        if not candidate or not os.path.exists(candidate):
            continue
        try:
            result = subprocess.run(
                [candidate, "ip", "-4"], capture_output=True, text=True, timeout=10
            )
        except (OSError, subprocess.SubprocessError):
            continue
        lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        if lines:
            return lines[0]
    return ""


def resolve_bind(spec: str) -> str:
    """`auto` ⇒ 本机当前 LAN 地址（回退 tailnet）；其它 ⇒ 原样返回。"""
    if spec != "auto":
        return spec
    address = _default_route_ip() or _tailscale_ip()
    if not address:
        raise SystemExit("无法解析本机当前地址(auto) ⇒ 请显式给 --bind <IP>")
    return address


def build_allow_nets(bind_ip: str, extra: list[str]) -> tuple:
    """允许的来源网段 = 绑定地址所在 /24 + 127.0.0.0/8 + 显式追加。"""
    nets = [ipaddress.ip_network("127.0.0.0/8")]
    try:
        nets.append(ipaddress.ip_network(f"{bind_ip}/24", strict=False))
    except ValueError:
        pass
    for cidr in extra:
        nets.append(ipaddress.ip_network(cidr))
    return tuple(nets)


def allowed(peer_ip: str, nets: tuple) -> bool:
    try:
        addr = ipaddress.ip_address(peer_ip)
    except ValueError:
        return False
    return any(addr in net for net in nets)


def pipe(src: socket.socket, dst: socket.socket) -> None:
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def handle(client: socket.socket) -> None:
    try:
        up = socket.create_connection((UP_HOST, UP_PORT), timeout=10)
    except OSError:
        client.close()
        return
    t1 = threading.Thread(target=pipe, args=(client, up), daemon=True)
    t2 = threading.Thread(target=pipe, args=(up, client), daemon=True)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    client.close()
    up.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bind", default=BIND_HOST, help="监听 IP(auto = 本机当前 LAN 地址)")
    ap.add_argument("--port", type=int, default=BIND_PORT)
    ap.add_argument("--allow-cidr", action="append", default=[], help="额外允许的来源网段(可重复)")
    args = ap.parse_args()

    bind_ip = resolve_bind(args.bind)
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    for attempt in range(2):
        try:
            srv.bind((bind_ip, args.port))
            break
        except OSError as exc:
            if args.bind != "auto" or attempt == 1:
                raise
            bind_ip = resolve_bind("auto")
            print(f"LAN_PROXY_SHARE 绑定失败({exc}) ⇒ 重新解析为 {bind_ip} 重试", flush=True)
    allow_nets = build_allow_nets(bind_ip, args.allow_cidr)
    srv.listen(128)
    print(f"LAN_PROXY_SHARE {bind_ip}:{args.port} -> {UP_HOST}:{UP_PORT} allow={allow_nets}", flush=True)
    while True:
        client, addr = srv.accept()
        if not allowed(addr[0], allow_nets):
            print(f"DENY {addr[0]}", flush=True)
            client.close()
            continue
        threading.Thread(target=handle, args=(client,), daemon=True).start()


if __name__ == "__main__":
    main()

