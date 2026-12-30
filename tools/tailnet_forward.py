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

# ⚠ 探测参数（2026-12-24 加固，根因见 fleet-ops 事故台账 §13）：
#   旧实现把"CLI 探测失败"与"tailnet IPv4 真的消失"混为一谈 ⇒ tailscale CLI
#   一次 5 s 超时就被判成"地址消失" ⇒ rc=1 退出 ⇒ launchd 15 s 后重启 ⇒
#   端口转发反复中断（实测 12 小时内 4 轮 bind → 退出 → 重启）。
#   ⇒ 探测超时放宽到 10 s + 内部重试；判定改为三态 + 去抖。
RESOLVE_TIMEOUT = int(os.environ.get("TAILNET_FORWARD_RESOLVE_TIMEOUT", "10"))
RESOLVE_RETRY = max(1, int(os.environ.get("TAILNET_FORWARD_RESOLVE_RETRY", "2")))
# 连续几次确认"地址消失"才退出（每次间隔 30 s）⇒ 默认 90 s 持续消失才让 launchd 重启
MISS_TOLERANCE = max(1, int(os.environ.get("TAILNET_FORWARD_MISS_TOLERANCE", "3")))
# 连续几次"探测失败(unknown)"后按消失处理（默认 10 次 = 5 分钟）⇒ daemon 真死时仍能自愈
UNKNOWN_TOLERANCE = max(1, int(os.environ.get("TAILNET_FORWARD_UNKNOWN_TOLERANCE", "10")))


def _tailscale_cmd() -> list[str]:
    cmd = [TAILSCALE]
    if TAILSCALE_SOCKET:
        cmd.append(f"--socket={TAILSCALE_SOCKET}")
    return cmd


def resolve_tailnet_ipv4() -> tuple[str, str | None]:
    """探测 tailnet IPv4，返回 (状态, 地址)。

    状态三态化（2026-12-24）：
      "ok"      —— daemon 正常应答且给出 100.x 地址
      "gone"    —— daemon 正常应答但**没有** 100.x 地址（真·地址消失）
      "unknown" —— CLI 超时/非 0 退出（**只是探测失败，不等于地址消失**）
    """
    for _ in range(RESOLVE_RETRY):
        try:
            out = subprocess.run(
                _tailscale_cmd() + ["ip", "-4"], capture_output=True, text=True,
                timeout=RESOLVE_TIMEOUT,
            )
        except Exception:
            time.sleep(1)
            continue
        if out.returncode == 0:
            for line in out.stdout.splitlines():
                line = line.strip()
                if line.startswith("100."):
                    return "ok", line
            return "gone", None
        time.sleep(1)
    return "unknown", None


def liveness_verdict(miss: int, unknown: int) -> str:
    """存活判定（纯函数，便于合同测试）。

    返回: "continue" | "gone" | "unknown_timeout"
      - miss    = 连续确认"地址消失"的次数
      - unknown = 连续"探测失败"的次数
    ⚠ 探测失败**不等于**地址消失 ⇒ 未知状态只在连续失败够多次后才升级为退出。
    """
    if miss >= MISS_TOLERANCE:
        return "gone"
    if unknown >= UNKNOWN_TOLERANCE:
        return "unknown_timeout"
    return "continue"


# 连接与转发的硬上界/行为参数（2026-12-30）：防止半开或静默客户端把转发线程永久挂在 recv 上。
RELAY_SOCKET_TIMEOUT = 30.0
THREAD_SPAWN_BACKOFF = 0.5


def _set_tcp_nodelay(sock: socket.socket) -> None:
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass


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
    upstream = None
    try:
        _set_tcp_nodelay(client)
        client.settimeout(RELAY_SOCKET_TIMEOUT)
        upstream = socket.create_connection(("127.0.0.1", upstream_port), timeout=10)
        _set_tcp_nodelay(upstream)
        upstream.settimeout(RELAY_SOCKET_TIMEOUT)
        t = threading.Thread(target=pipe, args=(client, upstream), daemon=True)
        t.start()
        pipe(upstream, client)
        t.join(timeout=5)
    except Exception:
        pass
    finally:
        for s in (client, upstream):
            if s is None:
                continue
            try:
                s.close()
            except Exception:
                pass


def serve_port(bind_ip: str, port: int) -> None:
    # 开机时 tailscaled 可能尚未把地址挂到 utun（Errno 49 EADDRNOTAVAIL）：
    # 原地重试绑定，不让监听器线程静默死掉而主进程空转。
    sock = None
    while True:
        candidate = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        candidate.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            candidate.bind((bind_ip, port))
            candidate.listen(64)
            sock = candidate
            break
        except OSError as exc:
            candidate.close()
            print(f"[forward] bind {bind_ip}:{port} 暂不可用({exc})，3s 后重试", flush=True)
            time.sleep(3)
    while True:
        try:
            client, _ = sock.accept()
        except Exception:
            break
        try:
            threading.Thread(target=handle, args=(client, port), daemon=True).start()
        except Exception as exc:
            # 瞬时 OS 线程创建失败不得退出 accept 循环（否则该端口监听死、其它端口转发也被主进程连坐退出）。
            print(f"[forward] {port} 线程启动失败({type(exc).__name__})，关闭本连接并退避重试", flush=True)
            try:
                client.close()
            except Exception:
                pass
            time.sleep(THREAD_SPAWN_BACKOFF)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bind", default=None, help="tailnet IPv4；省略则自动解析")
    ap.add_argument("--ports", required=True, help="逗号分隔，如 8000,1234,11434")
    args = ap.parse_args()

    ports = [int(p) for p in args.ports.split(",") if p.strip()]
    bind_ip = args.bind

    # tailscaled 可能尚未就绪：等待其分配 IPv4 地址
    for attempt in range(60):
        if bind_ip:
            break
        status, ip = resolve_tailnet_ipv4()
        if status == "ok" and ip:
            bind_ip = ip
            break
        print(f"[forward] tailnet IPv4 尚未就绪({status})，等待重试 ({attempt + 1}/60)", flush=True)
        time.sleep(5)

    if not bind_ip:
        print("[forward] 无法获得 tailnet IPv4，退出", file=sys.stderr)
        return 1

    print(f"[forward] bind={bind_ip} ports={ports} -> 127.0.0.1 同端口", flush=True)
    threads = [threading.Thread(target=serve_port, args=(bind_ip, p), daemon=True) for p in ports]
    for th in threads:
        th.start()

    # 守护：tailscaled 重启后地址可能变化，若绑定地址消失则退出让 launchd 拉起。
    # ⚠ 退出码必须是**非 0**：LaunchAgent 配的是 KeepAlive{SuccessfulExit:false}
    #   （只在失败时重启）。2026-12-11 实测：return 0 导致 tailscaled 重启后
    #   转发器再也没被拉起，9000 只剩 127.0.0.1 监听、tailnet 侧 000。
    miss = 0
    unknown = 0
    while True:
        time.sleep(30)
        if not all(th.is_alive() for th in threads):
            print("[forward] 监听器线程异常退出，主进程退出(rc=1)等待重启", flush=True)
            return 1
        status, _ip = resolve_tailnet_ipv4()
        if status == "ok":
            miss = 0
            unknown = 0
            continue
        if status == "unknown":
            unknown += 1
            print(f"[forward] tailnet IPv4 探测失败(≠消失) {unknown}/{UNKNOWN_TOLERANCE}，继续服务", flush=True)
        else:
            miss += 1
            print(f"[forward] tailnet IPv4 确认消失 ({miss}/{MISS_TOLERANCE})", flush=True)
        verdict = liveness_verdict(miss, unknown)
        if verdict == "unknown_timeout":
            print("[forward] 探测长期失败，判定地址已不可用，退出等待重启", flush=True)
            return 1
        if verdict == "gone":
            print("[forward] tailnet IPv4 消失，退出等待重启（rc=1 触发 launchd）", flush=True)
            return 1


if __name__ == "__main__":
    sys.exit(main())
