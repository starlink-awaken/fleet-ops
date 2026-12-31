#!/usr/bin/env python3
"""Genesis Metrics Exporter - node + oMLX + launchd + backup metrics for Prometheus"""
import glob
import json
import os
import subprocess
import time
import urllib.request
from prometheus_client import Counter, Gauge, start_http_server

# Node metrics
node_load1 = Gauge('node_load1', '1-minute load average')
node_load5 = Gauge('node_load5', '5-minute load average')
node_load15 = Gauge('node_load15', '15-minute load average')
node_memory_free_pages = Gauge('node_memory_free_pages', 'Free memory pages')
node_memory_active_pages = Gauge('node_memory_active_pages', 'Active memory pages')
node_disk_total_kb = Gauge('node_disk_total_kb', 'Total disk space in KB')
node_disk_used_kb = Gauge('node_disk_used_kb', 'Used disk space in KB')
node_disk_available_kb = Gauge('node_disk_available_kb', 'Available disk space in KB')
omlx_healthy = Gauge('omlx_healthy', 'oMLX server health status')
omlx_model_count = Gauge('omlx_model_count', 'Number of discovered models')
omlx_loaded_count = Gauge('omlx_loaded_count', 'Number of loaded models')
omlx_aliases = Gauge('omlx_aliases', 'Number of LiteLLM /v1/models aliases')
model_volume_dirs = Gauge('model_volume_dirs', 'Number of /Volumes/Model/models dirs')
model_volume_nonempty = Gauge('model_volume_nonempty', 'Number of non-empty model dirs')
genesis_service_up = Gauge('genesis_service_up', 'launchd service loaded and running', ['service'])
genesis_backup_age_seconds = Gauge('genesis_backup_age_seconds', 'Age of latest backup directory in seconds')
exporter_scrapes_total = Counter('genesis_exporter_scrapes_total', 'Total number of scrapes')

SERVICES = [
    "com.omlx.server", "com.genesis.metrics-exporter",
    "com.genesis.logship", "com.genesis.observation-sampler",
    "com.genesis.blackbox", "com.genesis.backup", "com.genesis.healthcheck",
    "com.fleetops.ops-console",
]

def sh(cmd, timeout=8):
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        return r.stdout
    except Exception:
        return ""

def collect_launchd():
    sysd = sh("launchctl print system")
    gui_ports = {"com.omlx.server": 8000, "com.fleetops.ops-console": 18634}
    for svc in SERVICES:
        loaded = any(l.strip().endswith(svc) for l in sysd.splitlines())
        if not loaded and svc in gui_ports:
            out = sh("lsof -nP -iTCP:%d -sTCP:LISTEN -t | head -1" % gui_ports[svc])
            loaded = bool(out.strip())
        genesis_service_up.labels(service=svc).set(1 if loaded else 0)

def collect_backup_age():
    try:
        dirs = sorted(d for d in glob.glob(os.path.expanduser("~/monitoring/backups/*")) if os.path.isdir(d))
        if dirs:
            genesis_backup_age_seconds.set(time.time() - os.path.getmtime(dirs[-1]))
        else:
            genesis_backup_age_seconds.set(-1)
    except Exception:
        genesis_backup_age_seconds.set(-1)

def collect_model_counts():
    try:
        key_path = os.path.expanduser('~/.config/aetherforge/api_key')
        key = open(key_path).read().strip()
        req = urllib.request.Request('http://127.0.0.1:4000/v1/models', headers={'Authorization': 'Bearer ' + key})
        data = json.loads(urllib.request.urlopen(req, timeout=5).read())
        omlx_aliases.set(len(data.get('data', [])))
    except Exception:
        omlx_aliases.set(-1)
    try:
        base = '/Volumes/Model/models'
        dirs = [os.path.join(base, e) for e in os.listdir(base) if os.path.isdir(os.path.join(base, e))]
        model_volume_dirs.set(len(dirs))
        model_volume_nonempty.set(sum(1 for d in dirs if os.listdir(d)))
    except Exception:
        model_volume_dirs.set(-1); model_volume_nonempty.set(-1)

def collect_metrics():
    exporter_scrapes_total.inc()
    try:
        load = os.getloadavg()
        node_load1.set(load[0]); node_load5.set(load[1]); node_load15.set(load[2])
    except Exception:
        pass
    try:
        out = subprocess.check_output(['vm_stat'], text=True, timeout=5)
        for line in out.split('\n'):
            if 'Pages free' in line:
                node_memory_free_pages.set(int(line.split(':')[1].strip().rstrip('.')))
            if 'Pages active' in line:
                node_memory_active_pages.set(int(line.split(':')[1].strip().rstrip('.')))
    except Exception:
        pass
    try:
        out = subprocess.check_output(['df', '-k', '/'], text=True, timeout=5)
        parts = out.strip().split('\n')[1].split()
        node_disk_total_kb.set(int(parts[1])); node_disk_used_kb.set(int(parts[2])); node_disk_available_kb.set(int(parts[3]))
    except Exception:
        pass
    try:
        resp = urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=5)
        data = json.loads(resp.read())
        omlx_healthy.set(1)
        omlx_model_count.set(data.get('engine_pool', {}).get('model_count', 0))
        omlx_loaded_count.set(data.get('engine_pool', {}).get('loaded_count', 0))
    except Exception:
        omlx_healthy.set(0)
    try:
        collect_model_counts()
        collect_launchd()
        collect_backup_age()
    except Exception:
        pass

if __name__ == '__main__':
    start_http_server(9100, addr="127.0.0.1")
    print('Genesis Metrics Exporter running on port 9100')
    while True:
        collect_metrics()
        time.sleep(15)
