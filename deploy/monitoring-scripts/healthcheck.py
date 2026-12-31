#!/usr/bin/env python3
"""Genesis Daily Healthcheck - endpoints(auth-aware) + authorized_keys + launchd + observations + retention"""
import glob
import json
import os
import subprocess
import time as _time
from datetime import datetime, timezone

OUT_DIR = os.path.expanduser("~/monitoring/healthcheck")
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


def curl_code(url, timeout=4, auth=False):
    cmd = ["curl", "--noproxy", "*", "-s", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", str(timeout)]
    if auth and SVC_AUTH:
        cmd += ["-u", SVC_AUTH[0] + ":" + SVC_AUTH[1]]
    cmd.append(url)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 2)
        return r.stdout.strip()
    except Exception:
        return "000"


def sh(cmd, timeout=8):
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        return r.stdout.strip()
    except Exception:
        return ""


now = datetime.now(timezone.utc)
report = {"ts_utc": now.isoformat(), "host": "unit-mac-04", "checks": {}}

# 1) Endpoints (auth-aware for prometheus/alertmanager)
endpoints = {
    "omlx": "http://127.0.0.1:8000/health",
    "prometheus": "http://genesis-prometheus.starling-lungfish.ts.net:9090/-/healthy",
    "grafana": "http://genesis-grafana.starling-lungfish.ts.net:3000/api/health",
    "alertmanager": "http://genesis-alertmanager.starling-lungfish.ts.net:9093/-/healthy",
    "loki": "http://genesis-loki.starling-lungfish.ts.net:3100/ready",
    "alert_sink": "http://genesis-alert-sink.starling-lungfish.ts.net:9099/health",
    "blackbox": "http://127.0.0.1:9115/",
    "ops_console": "http://unit-mac-04.starling-lungfish.ts.net:18634/",
    "bark_bridge": "http://127.0.0.1:9098/health",
}
AUTH_ENDPOINTS = {"prometheus", "alertmanager"}
report["checks"]["endpoints"] = {k: curl_code(v, auth=(k in AUTH_ENDPOINTS)) for k, v in endpoints.items()}

# 2) authorized_keys (SSH lockout prevention)
ak = os.path.expanduser("~/.ssh/authorized_keys")
count, main_key = 0, 0
try:
    with open(ak) as f:
        lines = [l for l in f.read().splitlines() if l.strip()]
    count = len(lines)
    main_key = sum(1 for l in lines if "xiamingxing725@gmail.com" in l)
except Exception:
    count = -1
report["checks"]["authorized_keys"] = {
    "path": ak, "line_count": count, "main_key_present": main_key > 0,
    "status": "OK" if main_key > 0 else "ALERT_MAIN_KEY_MISSING"
}

# 3) launchd services (gui + system domains)
svcs = ["com.local.work-agent.studio-omlx-headless", "com.genesis.metrics-exporter",
        "com.genesis.logship", "com.genesis.observation-sampler",
        "com.genesis.blackbox", "com.genesis.backup", "com.genesis.healthcheck",
        "com.fleetops.ops-console"]
out = sh("launchctl list")
sys_out = sh("launchctl print system")
svc_state = {}
for s in svcs:
    line = next((l for l in out.splitlines() if l.endswith(s)), None)
    if line:
        parts = line.split()
        svc_state[s] = {"loaded": True, "domain": "gui",
                        "pid": parts[0] if parts else "-",
                        "last_exit": parts[1] if len(parts) > 1 else "?"}
        continue
    sys_line = next((l for l in sys_out.splitlines() if l.strip().endswith(s)), None)
    if sys_line:
        toks = sys_line.split()
        svc_state[s] = {"loaded": True, "domain": "system",
                        "pid": toks[0] if toks else "-",
                        "last_exit": toks[1] if len(toks) > 1 else "?"}
    else:
        svc_state[s] = {"loaded": False, "domain": None, "pid": None, "last_exit": None}
report["checks"]["launchd"] = svc_state

# 4) Observation freshness (last 2 local-date files)
today = now.astimezone().strftime("%Y-%m-%d")
obs_dir = os.path.expanduser("~/monitoring/observations")
obs_lines, newest_age_min = 0, None
try:
    files = sorted(glob.glob(os.path.join(obs_dir, "*.jsonl")))[-2:]
    for fp in files:
        with open(fp) as f:
            lines = f.readlines()
        if fp.endswith(today + ".jsonl"):
            obs_lines = len(lines)
        if lines:
            ts = datetime.fromisoformat(json.loads(lines[-1])["ts_utc"])
            age = (now - ts).total_seconds() / 60.0
            if newest_age_min is None or age < newest_age_min:
                newest_age_min = age
except Exception:
    pass
obs_ok = newest_age_min is not None and newest_age_min <= 90
report["checks"]["observations"] = {
    "today_file_lines": obs_lines,
    "newest_sample_age_min": None if newest_age_min is None else round(newest_age_min, 1),
    "status": "OK" if obs_ok else "WARN_STALE_SAMPLES",
}

# 5) oMLX model count + disk
try:
    h = json.loads(sh("curl -s --max-time 4 http://127.0.0.1:8000/health"))
    report["checks"]["omlx_models"] = (h.get("engine_pool") or {}).get("model_count")
except Exception:
    report["checks"]["omlx_models"] = None
report["checks"]["root_disk_used_pct"] = sh("df -k / | tail -1 | awk '{print $5}'")

# 5.5) Watchdog freshness (Prometheus -> Alertmanager -> alert sink on genesis-obs-01)
watchdog_age_min = None
try:
    raw_wd = sh("curl --noproxy '*' -s --max-time 4 http://genesis-alert-sink.starling-lungfish.ts.net:9099/latest_watchdog")
    if raw_wd:
        wd = json.loads(raw_wd)
        if wd.get("age_min") is not None:
            watchdog_age_min = float(wd["age_min"])
except Exception:
    pass
watchdog_ok = watchdog_age_min is not None and watchdog_age_min <= 20
report["checks"]["watchdog"] = {
    "age_min": None if watchdog_age_min is None else round(watchdog_age_min, 1),
    "status": "OK" if watchdog_ok else "WARN_STALE_WATCHDOG",
}

# 6) Retention cleanup (90 days) for JSONL artifacts
_cutoff = _time.time() - 90 * 86400
_pruned = 0
for _d in ["observations", "alerts", "healthcheck"]:
    _dirp = os.path.expanduser("~/monitoring/" + _d)
    if not os.path.isdir(_dirp):
        continue
    for _fn in os.listdir(_dirp):
        if _fn.endswith(".jsonl"):
            _fp = os.path.join(_dirp, _fn)
            try:
                if os.path.getmtime(_fp) < _cutoff:
                    os.remove(_fp)
                    _pruned += 1
            except Exception:
                pass
report["checks"]["retention_pruned"] = _pruned

# Verdict: FAIL on hard issues, WARN on soft issues
alerts, warns = [], []
for k, v in report["checks"]["endpoints"].items():
    if v != "200":
        alerts.append("endpoint_" + k + "=" + str(v))
if report["checks"]["authorized_keys"]["status"] != "OK":
    alerts.append("authorized_keys_main_missing")
for s, st in svc_state.items():
    if not st["loaded"]:
        alerts.append("launchd_missing:" + s)
if not obs_ok:
    warns.append("stale_observation_samples")
if not watchdog_ok:
    warns.append("stale_watchdog")
report["alerts"] = alerts
report["warnings"] = warns
report["verdict"] = "FAIL" if alerts else ("WARN" if warns else "PASS")

with open(os.path.join(OUT_DIR, "latest.json"), "w") as f:
    json.dump(report, f, ensure_ascii=False, indent=1)
with open(os.path.join(OUT_DIR, today + ".jsonl"), "a") as f:
    f.write(json.dumps(report, ensure_ascii=False) + "\n")

print(json.dumps({"verdict": report["verdict"], "alerts": alerts, "warnings": warns,
                  "endpoints": report["checks"]["endpoints"]}, ensure_ascii=False))
raise SystemExit({"PASS": 0, "WARN": 1, "FAIL": 2}[report["verdict"]])
