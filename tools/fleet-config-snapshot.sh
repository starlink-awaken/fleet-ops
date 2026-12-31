#!/bin/bash
# fleet-config-snapshot.sh — 关键配置定期快照（回滚点）
# 每日 05:20 运行，保留 14 天
set -uo pipefail

SNAP_DIR="$HOME/.local/state/fleet-ops/change-snapshots"
KEEP_DAYS=14
CHANGE_LOG="$HOME/Project/fleet-ops/tools/fleet-change-log.sh"

components=(
  grafana-ini
  grafana-ds
  grafana-alert
  prometheus
  prometheus-rules
  registry
)

ok=0; fail=0
for c in "${components[@]}"; do
  if "$CHANGE_LOG" snapshot "$c" >/dev/null 2>&1; then
    ok=$((ok+1))
  else
    fail=$((fail+1))
    echo "FAIL: $c" >&2
  fi
done

# 清理旧快照
find "$SNAP_DIR" -mindepth 2 -maxdepth 2 -type d -mtime +$KEEP_DAYS -exec rm -rf {} + 2>/dev/null

echo "{\"ts\":\"$(date -u +%Y-%m-%dT%H:%M:%SZ)\",\"ok\":$ok,\"fail\":$fail}" >> "$HOME/.local/state/fleet-ops/config-snapshot.jsonl"
echo "配置快照: $ok 成功 / $fail 失败"
exit 0