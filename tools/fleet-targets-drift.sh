#!/bin/bash
# fleet-targets-drift.sh — Prometheus 采集目标漂移检测（只读检测 + 报告，不自动改 file_sd）
# 口径：instance 对应 hosts.toml 的 lan_ip（有线 LAN 优先采集）或 tailnet_ip 均视为在册有效地址；
#       只有既不在 tailnet 节点里、也不属于该实例台账 lan_ip 的 IP 才计为 stale/removed。
set -uo pipefail

FLEET_REPO="${FLEET_OPS_REPO:-$HOME/Project/fleet-ops}"
FILE_SD="$HOME/monitoring/prometheus-fleet/file_sd/node-fleet.json"
LOG="$HOME/.local/state/fleet-ops/targets-drift.jsonl"
mkdir -p "$(dirname "$LOG")"

if [ ! -f "$FILE_SD" ]; then
  echo "ERROR: file_sd 不存在: $FILE_SD"
  exit 1
fi

python3 - "$FILE_SD" "$LOG" "$FLEET_REPO/inventory/hosts.toml" <<'PY'
import json, re, subprocess, sys
from datetime import datetime, timezone

file_sd_path, log_path, hosts_toml_path = sys.argv[1], sys.argv[2], sys.argv[3]

file_sd = json.load(open(file_sd_path, encoding="utf-8"))
sd_targets = []  # (ip, instance)
for entry in file_sd:
    inst = (entry.get("labels") or {}).get("instance", "?")
    for target in entry.get("targets", []):
        sd_targets.append((target.split(":")[0], inst))

# 解析 inventory/hosts.toml（只用标准库 re，兼容系统 python3.9 无 tomllib）
inst_ips = {}
try:
    text = open(hosts_toml_path, encoding="utf-8").read()
    parts = re.split(r'(?m)^[ \t]*\[\[([A-Za-z0-9_]+)\]\][ \t]*$', text)
    for i in range(1, len(parts) - 1, 2):
        if parts[i] != "host":
            continue
        body = parts[i + 1]
        def val(k, b=body):
            m = re.search(r'(?m)^[ \t]*' + re.escape(k) + r'[ \t]*=[ \t]*"([^"]*)"', b)
            return m.group(1) if m else ""
        hid = val("id")
        ips = {x for x in (val("tailnet_ip"), val("lan_ip")) if x}
        for name in {hid, val("access_name"), val("tailnet_name")} - {""}:
            inst_ips.setdefault(name, set()).update(ips)
except OSError:
    pass

out = subprocess.run(["tailscale", "status", "--json"],
                     capture_output=True, text=True, timeout=30).stdout
ts = json.loads(out)
ts_nodes = {}
self_node = ts.get("Self") or {}
self_dns = (self_node.get("DNSName") or "").rstrip(".")
self_name = self_dns.split(".")[0] if self_dns else "self"
for ip in (self_node.get("TailscaleIPs") or []):
    ts_nodes[ip] = self_name
for peer in (ts.get("Peer") or {}).values():
    dns = (peer.get("DNSName") or "").rstrip(".")
    name = dns.split(".")[0] if dns else ""
    ips = peer.get("TailscaleIPs") or []
    if name and ips:
        ts_nodes[ips[0]] = name

removed = {}
lan_used = 0
for ip, inst in sd_targets:
    if ip in ts_nodes:
        continue
    valid_inst_ips = inst_ips.get(inst, set())
    if ip in valid_inst_ips:
        lan_used += 1
        continue
    removed[ip] = inst

unmonitored = {ip: ts_nodes[ip] for ip in ts_nodes if ip not in {t[0] for t in sd_targets}}
# 统计（与既有口径保持兼容：unmonitored 仅指 tailnet 节点未出现在 file_sd 目标里）
rec = {
    "ts": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    "file_sd_targets": len({t[0] for t in sd_targets}),
    "tailscale_nodes": len(ts_nodes),
    "lan_preferred_count": lan_used,
    "removed_from_tailnet": removed,
    "unmonitored_nodes": unmonitored,
}
with open(log_path, "a", encoding="utf-8") as f:
    f.write(json.dumps(rec, ensure_ascii=False) + "\n")

print(f"file_sd 目标: {len({t[0] for t in sd_targets})}")
print(f"tailnet 节点: {len(ts_nodes)}")
print()

if removed:
    print(f"⚠️  file_sd 中有但 tailnet 中不存在（{len(removed)}）:")
    for ip, inst in sorted(removed.items()):
        print(f"   {inst:<20} {ip}")
else:
    print("✅ file_sd 所有目标都在 tailnet 中（或为本实例台账 lan_ip）")

print()
if unmonitored:
    print(f"⚠️  tailnet 中有但未纳入监控（{len(unmonitored)}）:")
    for ip, name in sorted(unmonitored.items(), key=lambda x: x[1]):
        print(f"   {name:<20} {ip}")
else:
    print("✅ tailnet 所有节点都已纳入监控")
PY
