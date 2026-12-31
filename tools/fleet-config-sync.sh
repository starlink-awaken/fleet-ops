#!/bin/bash
# fleet-config-sync.sh — MBP 监控配置 → obs-01 冷备同步
#
# 把 MBP 上的关键配置推到 obs-01，作为只读观测中枢的配置备份。
# obs-01 不能直接抓舰队节点 9100（ACL 限制），所以只做配置冷备，
# 不做采集。故障时 obs-01 可以读自己的 Prometheus（观测栈自监控）。
set -uo pipefail

REMOTE="root@100.108.26.53"
REMOTE_DIR="/opt/genesis/monitoring/cold-backup"
LOG="$HOME/.local/state/fleet-ops/config-sync.jsonl"

mkdir -p "$HOME/.local/state/fleet-ops"
ts=$(date -u +%Y-%m-%dT%H:%M:%SZ)

ssh -o BatchMode=yes -o ConnectTimeout=25 "$REMOTE" "mkdir -p $REMOTE_DIR" 2>/dev/null || {
  echo "{\"ts\":\"$ts\",\"status\":\"ssh_failed\"}" >> "$LOG"
  exit 1
}

# 要同步的文件：本地路径 空格 远端相对路径
FILES="
$HOME/monitoring/prometheus-fleet/prometheus.yml prometheus.yml
$HOME/monitoring/prometheus-fleet/rules/fleet-node-exporter.rules.yml rules/fleet-node-exporter.rules.yml
$HOME/monitoring/prometheus-fleet/rules/fleet-deep-coverage.rules.yml rules/fleet-deep-coverage.rules.yml
"

ok=0; fail=0
while read -r src dst; do
  [ -z "$src" ] && continue
  [ -f "$src" ] || { echo "{\"ts\":\"$ts\",\"file\":\"$dst\",\"status\":\"missing_local\"}" >> "$LOG"; fail=$((fail+1)); continue; }
  remote_dst_dir="$REMOTE_DIR/$(dirname "$dst")"
  ssh -o BatchMode=yes -o ConnectTimeout=25 "$REMOTE" "mkdir -p $remote_dst_dir" 2>/dev/null || true
  if scp -q -o BatchMode=yes -o ConnectTimeout=25 "$src" "$REMOTE:$REMOTE_DIR/$dst" 2>/dev/null; then
    echo "{\"ts\":\"$ts\",\"file\":\"$dst\",\"status\":\"ok\"}" >> "$LOG"
    ok=$((ok+1))
  else
    echo "{\"ts\":\"$ts\",\"file\":\"$dst\",\"status\":\"failed\"}" >> "$LOG"
    fail=$((fail+1))
  fi
done <<< "$FILES"

echo "{\"ts\":\"$ts\",\"ok\":$ok,\"fail\":$fail}" >> "$LOG"
echo "配置同步: $ok 成功 / $fail 失败"
exit $fail
