#!/usr/bin/env python3
"""net-01 LAN 转发器：把 192.168.77.237:7890 转发到本机 mihomo 127.0.0.1:7890。

背景：mihomo v1.19.3 的 bind-address 未生效，只监听 127.0.0.1；本转发器补上 LAN 入口。
约束：只绑 LAN IP（非 0.0.0.0），只接受 192.168.77.0/24 来源，避免开放代理。
无凭据、无订阅内容——纯 TCP 转发。
"""
import argparse
import ipaddress
import socket
import threading

BIND_HOST = "192.168.77.237"
BIND_PORT = 7890
UP_HOST = "127.0.0.1"
UP_PORT = 7890
ALLOW_NET = ipaddress.ip_network("192.168.77.0/24")


def allowed(peer_ip: str) -> bool:
    try:
        return ipaddress.ip_address(peer_ip) in ALLOW_NET
    except ValueError:
        return False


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
        peer = client.getpeername()[0]
        if not allowed(peer):
            client.close()
            return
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
    ap.add_argument("--bind", default=BIND_HOST)
    ap.add_argument("--port", type=int, default=BIND_PORT)
    args = ap.parse_args()
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((args.bind, args.port))
    srv.listen(128)
    print(f"LAN forward {args.bind}:{args.port} -> {UP_HOST}:{UP_PORT}", flush=True)
    while True:
        client, _ = srv.accept()
        threading.Thread(target=handle, args=(client,), daemon=True).start()


if __name__ == "__main__":
    main()
