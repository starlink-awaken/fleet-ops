#!/usr/bin/env python3
"""i9 (unit-node-04) journal 实时外发转发器（标准库，零包依赖）。

有界内存队列（满时自动丢弃最旧行，绝不拖垮或撑爆本机 journald），
TCP 发送成功才从队列弹出（未确认批次留在有界队列内，重连后补发，溢出自然丢弃最旧），
支持指数退避重连与 journalctl 子进程退出后自动重拉。
"""
from __future__ import annotations

import argparse
import collections
import json
import signal
import socket
import subprocess
import threading
import time

BATCH = 50


class Forwarder:
    def __init__(self, target: str, port: int, max_buffer: int = 2000, reconnect_max_sec: float = 30.0):
        self.target = target
        self.port = port
        self.q: collections.deque = collections.deque(maxlen=max_buffer)
        self.cond = threading.Condition()
        self.stop_event = threading.Event()
        self.reconnect_max_sec = reconnect_max_sec

    def enqueue(self, line: str) -> None:
        with self.cond:
            self.q.append(line)
            self.cond.notify_all()

    def stop(self) -> None:
        with self.cond:
            self.stop_event.set()
            self.cond.notify_all()

    def run(self) -> None:
        backoff = 1.0
        while not self.stop_event.is_set():
            with self.cond:
                while not self.q and not self.stop_event.is_set():
                    self.cond.wait(timeout=1.0)
                batch = list(self.q)[:BATCH]
            if not batch:
                continue
            payload = "".join(json.dumps({"m": line}, ensure_ascii=False) + "\n" for line in batch).encode("utf-8")
            try:
                with socket.create_connection((self.target, self.port), timeout=5.0) as s:
                    s.settimeout(5.0)
                    s.sendall(payload)
                with self.cond:
                    for _ in range(min(len(batch), len(self.q))):
                        self.q.popleft()
                backoff = 1.0
            except OSError:
                time.sleep(backoff)
                backoff = min(self.reconnect_max_sec, backoff * 2)


def run_journal_reader(fwd: Forwarder) -> None:
    proc = None
    while not fwd.stop_event.is_set():
        try:
            proc = subprocess.Popen(
                ["journalctl", "-b", "-f", "-n", "0", "--no-pager", "-o", "short-iso"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1,
            )
            for line in proc.stdout:
                if fwd.stop_event.is_set():
                    break
                s = line.rstrip("\n")
                if s:
                    fwd.enqueue(s)
        except Exception:
            pass
        finally:
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
        fwd.stop_event.wait(timeout=2.0)


def main() -> int:
    ap = argparse.ArgumentParser(description="i9 journal 实时外发转发器")
    ap.add_argument("--target", default="192.168.77.214")
    ap.add_argument("--port", type=int, default=15140)
    ap.add_argument("--max-buffer", type=int, default=2000)
    args = ap.parse_args()
    fwd = Forwarder(args.target, args.port, max_buffer=args.max_buffer)

    def _sig(_signum, _frame):
        fwd.stop()

    signal.signal(signal.SIGTERM, _sig)
    signal.signal(signal.SIGINT, _sig)
    rt = threading.Thread(target=run_journal_reader, args=(fwd,), daemon=True)
    rt.start()
    try:
        fwd.run()
    finally:
        fwd.stop()
        rt.join(timeout=8)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
