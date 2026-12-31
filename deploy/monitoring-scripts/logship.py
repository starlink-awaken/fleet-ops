#!/usr/bin/env python3
"""Genesis Loki Log Shipper - tails service logs, pushes to Loki HTTP API"""
import json
import os
import time
import urllib.request
from datetime import datetime, timezone

LOKI_URL = "http://genesis-loki.starling-lungfish.ts.net:3100/loki/api/v1/push"
STATE_DIR = os.path.expanduser("~/monitoring/logship")
STATE_FILE = os.path.join(STATE_DIR, "offsets.json")
os.makedirs(STATE_DIR, exist_ok=True)

SOURCES = [
    (os.path.expanduser("~/.omlx/logs/server.log"), {"job": "omlx", "file": "server.log"}),
    (os.path.expanduser("~/.omlx/logs/server-error.log"), {"job": "omlx", "file": "server-error.log"}),
    (os.path.expanduser("~/monitoring/prometheus/prometheus.log"), {"job": "prometheus", "file": "prometheus.log"}),
    (os.path.expanduser("~/monitoring/prometheus/prometheus-error.log"), {"job": "prometheus", "file": "prometheus-error.log"}),
    (os.path.expanduser("~/monitoring/grafana-12.4.2/grafana.log"), {"job": "grafana", "file": "grafana.log"}),
    (os.path.expanduser("~/monitoring/grafana-12.4.2/grafana-error.log"), {"job": "grafana", "file": "grafana-error.log"}),
    (os.path.expanduser("~/monitoring/alertmanager-0.28.1.darwin-arm64/alertmanager.log"), {"job": "alertmanager", "file": "alertmanager.log"}),
    (os.path.expanduser("~/monitoring/alertmanager-0.28.1.darwin-arm64/alertmanager-error.log"), {"job": "alertmanager", "file": "alertmanager-error.log"}),
    (os.path.expanduser("~/monitoring/loki/loki.log"), {"job": "loki", "file": "loki.log"}),
    (os.path.expanduser("~/monitoring/loki/loki-error.log"), {"job": "loki", "file": "loki-error.log"}),
    (os.path.expanduser("~/monitoring/observations/sampler.log"), {"job": "sampler", "file": "sampler.log"}),
    (os.path.expanduser("~/monitoring/observations/sampler-error.log"), {"job": "sampler", "file": "sampler-error.log"}),
]

MAX_LINES_PER_FILE = 200
MAX_BYTES_PER_LINE = 4000

def load_offsets():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except Exception:
        return {}

def save_offsets(offsets):
    with open(STATE_FILE, "w") as f:
        json.dump(offsets, f)

def push(streams):
    payload = json.dumps({"streams": streams}).encode()
    req = urllib.request.Request(LOKI_URL, data=payload, headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=10) as resp:
        return resp.status

def main():
    offsets = load_offsets()
    streams = []
    for path, labels in SOURCES:
        if not os.path.exists(path):
            continue
        size = os.path.getsize(path)
        if path not in offsets:
            offsets[path] = size  # first sight: start at end, record for future
            continue
        off = offsets[path]
        if size < off:
            off = 0  # rotated/truncated: restart
        if size == off:
            continue
        with open(path, "rb") as f:
            f.seek(off)
            data = f.read(size - off)
        new_off = off + len(data)
        lines = data.decode("utf-8", errors="replace").splitlines()[-MAX_LINES_PER_FILE:]
        if not lines:
            offsets[path] = new_off
            continue
        now_ns = int(time.time() * 1e9)
        values = []
        for i, line in enumerate(lines):
            ts = str(now_ns + i)
            values.append([ts, line[:MAX_BYTES_PER_LINE]])
        streams.append({"stream": labels, "values": values})
        offsets[path] = new_off
    if streams:
        try:
            status = push(streams)
            print(f"pushed {len(streams)} streams, status={status}")
        except Exception as e:
            print(f"push failed: {e}")
            return 1  # don't save offsets if push failed
    save_offsets(offsets)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
