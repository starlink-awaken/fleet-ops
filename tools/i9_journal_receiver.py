#!/usr/bin/env python3
"""i9 journal 取证接收器（标准库，部署于 LXC genesis-obs-01，仅绑定内网 LAN IP）。

只接收 --allow 指定来源 IP 的 TCP 连接，逐行解析 JSON {"m": "..."}，以 O_APPEND 追加写入
当日文件（每行一次 write 系统调用立即落页缓存，接收端进程不受影响），默认保留最近 3 天。
"""
from __future__ import annotations

import argparse
import datetime
import glob
import json
import os
import socketserver
import threading
import time


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 16

    def __init__(self, addr, allow_ip: str, out_dir: str, keep_days: float = 3.0):
        self.allow_ip = allow_ip
        self.out_dir = out_dir
        self.keep_days = keep_days
        self._last_gc = 0.0
        self._gc_lock = threading.Lock()
        os.makedirs(out_dir, exist_ok=True)
        super().__init__(addr, Handler)

    def gc_old_files(self) -> None:
        now = time.time()
        with self._gc_lock:
            if now - self._last_gc < 600:
                return
            self._last_gc = now
            for p in glob.glob(os.path.join(self.out_dir, "unit-node-04-*.jsonl")):
                try:
                    if now - os.path.getmtime(p) > self.keep_days * 86400:
                        os.unlink(p)
                except OSError:
                    pass


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        if self.client_address[0] != self.server.allow_ip:
            self.server.close_request(self.request)
            return
        self.request.settimeout(30.0)
        f = self.request.makefile("rb")
        try:
            while True:
                raw = f.readline(65537)
                if not raw:
                    break
                if len(raw) > 65536:
                    continue
                try:
                    obj = json.loads(raw.decode("utf-8", "replace"))
                    msg = obj.get("m")
                    if not isinstance(msg, str):
                        continue
                except (ValueError, AttributeError):
                    continue
                now = datetime.datetime.now(datetime.timezone.utc)
                day = now.strftime("%Y%m%d")
                rec = {"received_at": now.isoformat(), "m": msg}
                data = (json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8")
                path = os.path.join(self.server.out_dir, f"unit-node-04-{day}.jsonl")
                fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
                try:
                    os.write(fd, data)
                finally:
                    os.close(fd)
            self.server.gc_old_files()
        except (OSError, TimeoutError):
            pass
        finally:
            try:
                f.close()
            except Exception:
                pass


def make_server(bind: str, port: int, allow_ip: str, out_dir: str, keep_days: float = 3.0) -> Server:
    os.umask(0o077)
    return Server((bind, port), allow_ip, out_dir, keep_days)


def main() -> int:
    ap = argparse.ArgumentParser(description="i9 journal 取证接收器")
    ap.add_argument("--bind", default="192.168.77.214")
    ap.add_argument("--port", type=int, default=15140)
    ap.add_argument("--allow", default="192.168.77.215")
    ap.add_argument("--out-dir", default="/opt/genesis/monitoring/i9-forensics/data")
    ap.add_argument("--keep-days", type=float, default=3.0)
    args = ap.parse_args()
    srv = make_server(args.bind, args.port, args.allow, args.out_dir, args.keep_days)
    try:
        srv.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
