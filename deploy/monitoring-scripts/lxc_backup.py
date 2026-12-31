#!/usr/bin/env python3
"""Genesis observability backup (Linux, migrated from unit-mac-04): Prometheus snapshot API + Loki data + Grafana db/provisioning/dashboards + Alertmanager config/data + alert audit + configs. Keep 7."""
import base64
import datetime
import glob
import json
import os
import re
import shutil
import tarfile
import urllib.request

BASE = os.path.expanduser("~/monitoring")
BACKUP_ROOT = os.path.join(BASE, "backups")
AUTH_FILE = os.path.expanduser("~/.config/genesis/service-auth.txt")
AUTH_LINE = open(AUTH_FILE).read().strip()
PROM_PASSWORD = AUTH_LINE.rsplit(":", 1)[1]
PROM_AUTH = base64.b64encode(("genesis:" + PROM_PASSWORD).encode()).decode()
stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
dest = os.path.join(BACKUP_ROOT, stamp)
os.makedirs(dest, exist_ok=True)
os.chmod(dest, 0o700)

ok = True

# 1) Prometheus snapshot via admin API
try:
    req = urllib.request.Request("http://127.0.0.1:9090/api/v1/admin/tsdb/snapshot", method="POST")
    req.add_header("Authorization", "Basic " + PROM_AUTH)
    resp = json.loads(urllib.request.urlopen(req, timeout=120).read())
    name = resp["data"]["name"]
    snap = os.path.join(BASE, "prometheus", "data", "snapshots", name)
    if os.path.isdir(snap):
        with tarfile.open(os.path.join(dest, "prometheus-snapshot.tar.gz"), "w:gz") as t:
            t.add(snap, arcname="prometheus-snapshot")
        shutil.rmtree(snap, ignore_errors=True)
    else:
        ok = False
        print("snapshot dir missing:", name)
except Exception as e:
    ok = False
    print("prometheus snapshot error:", e)

# 2) Loki data
try:
    with tarfile.open(os.path.join(dest, "loki-data.tar.gz"), "w:gz") as t:
        t.add(os.path.join(BASE, "loki-data"), arcname="loki-data")
except Exception as e:
    ok = False
    print("loki backup error:", e)

# 3) Grafana db + provisioning + dashboards
try:
    with tarfile.open(os.path.join(dest, "grafana.tar.gz"), "w:gz") as t:
        t.add(os.path.join(BASE, "grafana-12.4.2", "data", "grafana.db"), arcname="grafana.db")
        t.add(os.path.join(BASE, "grafana-12.4.2", "conf", "provisioning"), arcname="provisioning")
        t.add(os.path.join(BASE, "grafana-12.4.2", "dashboards"), arcname="dashboards")
except Exception as e:
    ok = False
    print("grafana backup error:", e)

# 4) Alertmanager config + data
try:
    with tarfile.open(os.path.join(dest, "alertmanager.tar.gz"), "w:gz") as t:
        t.add(os.path.join(BASE, "alertmanager-0.28.1.linux-amd64", "alertmanager.yml"), arcname="alertmanager.yml")
        t.add(os.path.join(BASE, "alertmanager-0.28.1.linux-amd64", "data"), arcname="data")
except Exception as e:
    ok = False
    print("alertmanager backup error:", e)

# 5) Alert sink audit JSONL
try:
    with tarfile.open(os.path.join(dest, "alerts-log.tar.gz"), "w:gz") as t:
        for f in sorted(glob.glob(os.path.join(BASE, "alerts", "*.jsonl"))):
            t.add(f, arcname=os.path.basename(f))
except Exception as e:
    ok = False
    print("alerts backup error:", e)

# 6) Config files (no service-auth secret)
try:
    with tarfile.open(os.path.join(dest, "configs.tar.gz"), "w:gz") as t:
        for rel in [
            "prometheus/prometheus.yml", "prometheus/alerts.yml", "prometheus/blackbox-rules.yml",
            "prometheus/web.config.yml", "loki/loki-config.yml",
            "alertmanager-0.28.1.linux-amd64/alertmanager.yml",
            "alertmanager-0.28.1.linux-amd64/web.config.yml",
            "grafana-12.4.2/conf/provisioning/datasources/prometheus.yml",
            "grafana-12.4.2/conf/provisioning/dashboards/genesis.yml",
            "alerts/sink.py", "backup.py",
        ]:
            p = os.path.join(BASE, rel)
            if os.path.exists(p):
                t.add(p, arcname=rel)
except Exception as e:
    ok = False
    print("configs backup error:", e)

# 7) Retention: keep newest 7
try:
    dirs = sorted(d for d in glob.glob(os.path.join(BACKUP_ROOT, "*")) if os.path.isdir(d))
    for d in dirs[:-7]:
        shutil.rmtree(d, ignore_errors=True)
except Exception as e:
    print("retention error:", e)

for f in glob.glob(os.path.join(dest, "*")):
    try:
        os.chmod(f, 0o600)
    except OSError:
        pass

print(json.dumps({"stamp": stamp, "ok": ok}))
raise SystemExit(0 if ok else 1)
