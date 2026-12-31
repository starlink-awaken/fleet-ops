#!/usr/bin/env python3
"""Genesis T01 Observation Sampler - hourly JSONL append"""
import json
import os
import subprocess
import time
from datetime import datetime, timezone

OUT_DIR = os.path.expanduser("~/monitoring/observations")
os.makedirs(OUT_DIR, exist_ok=True)

def load_svc_auth():
    try:
        with open(os.path.expanduser("~/.config/genesis/service-auth.txt")) as f:
            for line in f:
                if "genesis:" in line:
                    return ("genesis", line.split("genesis:")[-1].strip())
    except Exception:
        pass
    return None

SVC_AUTH = load_svc_auth()

def curl(url, timeout=5, auth=False):
    try:
        cmd = ["curl", "--noproxy", "*", "-s", "--max-time", str(timeout)]
        if auth and SVC_AUTH:
            cmd += ["-u", SVC_AUTH[0] + ":" + SVC_AUTH[1]]
        cmd.append(url)
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout+2)
        return r.stdout
    except Exception:
        return ""

now = datetime.now(timezone.utc)
record = {"ts_utc": now.isoformat()}

# oMLX health
health_raw = curl("http://127.0.0.1:8000/health")
try:
    h = json.loads(health_raw)
    record["omlx"] = {
        "status": h.get("status"),
        "default_model": h.get("default_model"),
        "model_count": (h.get("engine_pool") or {}).get("model_count"),
        "loaded_count": (h.get("engine_pool") or {}).get("loaded_count"),
    }
except Exception:
    record["omlx"] = {"status": "unreachable"}

# Metrics exporter key gauges
metrics_raw = curl("http://127.0.0.1:9100/metrics")
def gauge(name):
    for line in metrics_raw.split("\n"):
        if line.startswith(name + " "):
            try:
                return float(line.split(" ")[1])
            except Exception:
                return None
    return None
record["metrics"] = {
    "node_load1": gauge("node_load1"),
    "node_memory_free_pages": gauge("node_memory_free_pages"),
    "node_disk_used_kb": gauge("node_disk_used_kb"),
    "omlx_healthy": gauge("omlx_healthy"),
}

# Prometheus self check
prom_raw = curl("http://genesis-prometheus.starling-lungfish.ts.net:9090/-/healthy", auth=True)
record["prometheus"] = {"healthy": prom_raw.strip() == "Prometheus Server is Healthy." or "Healthy" in prom_raw}

# Grafana health
gf_raw = curl("http://genesis-grafana.starling-lungfish.ts.net:3000/api/health")
try:
    g = json.loads(gf_raw)
    record["grafana"] = {"database": g.get("database"), "version": g.get("version")}
except Exception:
    record["grafana"] = {"database": "unreachable"}

# Alertmanager health
am_raw = curl("http://genesis-alertmanager.starling-lungfish.ts.net:9093/-/healthy", auth=True)
record["alertmanager"] = {"healthy": am_raw.strip() == "OK"}

record["launchd"] = {}
for svc in ["com.omlx.server", "com.genesis.metrics-exporter", "com.genesis.logship", "com.genesis.observation-sampler", "com.genesis.blackbox"]:
    try:
        r = subprocess.run(["launchctl", "list"], capture_output=True, text=True, timeout=5)
        line = next((l for l in r.stdout.splitlines() if l.endswith(svc)), "absent") if r.stdout else "absent"
        record["launchd"][svc] = line.strip() or "absent"
    except Exception:
        record["launchd"][svc] = "error"

line = json.dumps(record, ensure_ascii=False)
path = os.path.join(OUT_DIR, now.astimezone().strftime("%Y-%m-%d") + ".jsonl")
with open(path, "a", encoding="utf-8") as f:
    f.write(line + "\n")
print("sampled", path)
