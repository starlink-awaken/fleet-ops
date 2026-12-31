#!/usr/bin/env python3
"""Genesis Alert Audit Sink - receives Alertmanager webhooks, appends to JSONL,
and forwards to the central alert gateway (R8 full-chain)."""
import glob
import json
import os
import urllib.request
from datetime import datetime, timezone
from http.server import HTTPServer, BaseHTTPRequestHandler

OUT_DIR = os.path.expanduser("~/monitoring/alerts")
GATEWAY_URL = os.environ.get("OBS_ALERT_FORWARD_URL", "http://alerts.starling-lungfish.ts.net/alert")
os.makedirs(OUT_DIR, exist_ok=True)

def forward(payload):
    """Best-effort forward to central gateway; never fail the local sink on forward error."""
    try:
        req = urllib.request.Request(
            GATEWAY_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            return resp.status
    except Exception:
        return None

class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        try:
            data = json.loads(body)
            record = {
                "received_at_utc": datetime.now(timezone.utc).isoformat(),
                "payload": data,
            }
            path = os.path.join(OUT_DIR, datetime.now().strftime("%Y-%m-%d") + ".jsonl")
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
            fwd_status = forward(data)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(("ok fwd=%s" % fwd_status).encode())
        except Exception as e:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(str(e).encode())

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

if __name__ == "__main__":
    HTTPServer(("127.0.0.1", 9099), Handler).serve_forever()
