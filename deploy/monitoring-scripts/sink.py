#!/usr/bin/env python3
"""Genesis Alert Audit Sink - receives Alertmanager webhooks, appends to JSONL,
and forwards to the central alert gateway (R8 full-chain).

v2 (2026-12-31): ThreadingHTTPServer（转发阻塞不影响 /health），转发绕开环境代理直连，
转发结果 fwd_status 落盘进审计 JSONL，失败原因写 stderr，静默 /health 访问日志刷屏。
"""
import glob
import json
import os
import sys
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

OUT_DIR = os.environ.get("GENESIS_SINK_OUT_DIR") or os.path.expanduser("~/monitoring/alerts")
GATEWAY_URL = os.environ.get("OBS_ALERT_FORWARD_URL", "http://alerts.starling-lungfish.ts.net/alert")
os.makedirs(OUT_DIR, exist_ok=True)

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def forward(payload):
    """Best-effort forward to central gateway via direct (non-proxy) opener; never fail local sink on error."""
    try:
        req = urllib.request.Request(
            GATEWAY_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with _OPENER.open(req, timeout=8) as resp:
            return resp.status
    except Exception as exc:
        print(f"{datetime.now(timezone.utc).isoformat()} forward failed: "
              f"{type(exc).__name__} {str(exc)[:120]}", file=sys.stderr, flush=True)
        return None


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path not in ("/alerts", "/alert"):
            self.send_response(404)
            self.end_headers()
            return
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        try:
            data = json.loads(body)
        except Exception:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b"invalid json")
            return
        fwd_status = forward(data)
        record = {
            "received_at_utc": datetime.now(timezone.utc).isoformat(),
            "fwd_status": fwd_status,
            "payload": data,
        }
        path = os.path.join(OUT_DIR, datetime.now().strftime("%Y-%m-%d") + ".jsonl")
        line = json.dumps(record, ensure_ascii=False) + "\n"
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line)
        except Exception as exc:
            print(f"local jsonl write failed: {type(exc).__name__}", file=sys.stderr, flush=True)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(("ok fwd=%s" % fwd_status).encode())

    def do_GET(self):
        if self.path == "/health":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")
        elif self.path == "/latest_watchdog":
            latest = None
            for fp in sorted(glob.glob(os.path.join(OUT_DIR, "*.jsonl")), reverse=True):
                try:
                    with open(fp, encoding="utf-8") as f:
                        for line in reversed(f.readlines()):
                            if '"Watchdog"' not in line:
                                continue
                            rec = json.loads(line)
                            ts = datetime.fromisoformat(rec["received_at_utc"])
                            age_min = (datetime.now(timezone.utc) - ts).total_seconds() / 60.0
                            latest = {"age_min": round(age_min, 1), "received_at_utc": rec["received_at_utc"]}
                            break
                except Exception:
                    continue
                if latest:
                    break
            if latest is not None:
                body = json.dumps(latest).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, fmt, *args):
        req_line = str(args[0]) if args else ""
        if req_line.startswith("GET /health ") or req_line.startswith("GET / "):
            return
        super().log_message(fmt, *args)


def create_server(host="127.0.0.1", port=9099):
    return ThreadingHTTPServer((host, port), Handler)


if __name__ == "__main__":
    create_server().serve_forever()
