#!/bin/bash
# fleet-targets-drift.sh — Prometheus 采集目标漂移检测
#
# 对比 file_sd/node-fleet.json 与 tailscale status --json：
#   1. file_sd 中有但 tailscale 中不存在的 IP（节点已移除/换 IP）
#   2. tailscale 中有但 file_sd 中没有的节点（新增节点未纳入监控）
#   3. IP 与 instance 标签对应关系（仅报告，不自动改）
#
# 设计原则：只读检测 + 报告，不自动修改 file_sd（名称映射是人工维护的，
# 盲目自动生成会破坏 bot-01 / unit-bot-01 这类短名↔全名映射）。
set -uo pipefail

FILE_SD="$HOME/monitoring/prometheus-fleet/file_sd/node-fleet.json"
LOG="$HOME/.local/state/fleet-ops/targets-drift.jsonl"
mkdir -p "$(dirname "$LOG")"

if [ ! -f "$FILE_SD" ]; then
  echo "ERROR: file_sd 不存在: $FILE_SD"
  exit 1
fi

python3 - "$FILE_SD" "$LOG" <<'PY'
import json, subprocess, sys
from datetime import datetime, timezone

file_sd_path, log_path = sys.argv[1], sys.argv[2]

# 1. 读 file_sd
file_sd = json.load(open(file_sd_path, encoding="utf-8"))
sd_ips = {}       # ip -> instance 标签
for entry in file_sd:
    inst = (entry.get("labels") or {}).get("instance", "?")
    for target in entry.get("targets", []):
        ip = target.split(":")[0]
        sd_ips[ip] = inst

# 2. 读 tailscale
try:
    out = subprocess.run(["tailscale", "status", "--json"],
                         capture_output=True, text=True, timeout=30).stdout
    ts = json.loads(out)
except Exception as e:
    print(f"ERROR: tailscale status 失败: {e}")
    raise SystemExit(2)

ts_nodes = {}     # ip -> DNS 短名
# Self（本机）也要算，否则 MBP 自己的目标会被误判为"已移除"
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

# 3. 漂移计算
removed = {ip: sd_ips[ip] for ip in sd_ips if ip not in ts_nodes}
unmonitored = {ip: ts_nodes[ip] for ip in ts_nodes if ip not in sd_ips}

rec = {
    "ts": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    "file_sd_targets": len(sd_ips),
    "tailscale_nodes": len(ts_nodes),
    "removed_from_tailnet": removed,
    "unmonitored_nodes": unmonitored,
}
with open(log_path, "a", encoding="utf-8") as f:
    f.write(json.dumps(rec, ensure_ascii=False) + "\n")

print(f"file_sd 目标: {len(sd_ips)}")
print(f"tailnet 节点: {len(ts_nodes)}")
print()

if removed:
    print(f"⚠️  file_sd 中有但 tailnet 中不存在（{len(removed)}）:")
    for ip, inst in sorted(removed.items()):
        print(f"   {inst:<20} {ip}")
else:
    print("✅ file_sd 所有目标都在 tailnet 中")

print()
if unmonitored:
    print(f"⚠️  tailnet 中有但未纳入监控（{len(unmonitored)}）:")
    for ip, name in sorted(unmonitored.items(), key=lambda x: x[1]):
        print(f"   {name:<20} {ip}")
else:
    print("✅ tailnet 所有节点都已纳入监控")
PY
