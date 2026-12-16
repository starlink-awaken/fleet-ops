#!/bin/bash
# model-fleet 定期健康检查：写入 evidence 日志，异常时留给告警链。
# launchd 每 10 分钟触发。
set -u
ROOT="/Users/xiamingxing/Project/fleet-ops"
EVID="$ROOT/evidence/model-fleet"
mkdir -p "$EVID"
TS=$(date -u +%Y%m%dT%H%M%SZ)
OUT="$EVID/health-$TS.json"

cd "$ROOT"
python3 tools/model_fleet/fleet.py health >"$OUT" 2>&1 || true

# 提取健康节点数，异常则写告警标记
HEALTHY=$(grep -o '健康节点: [0-9]*/[0-9]*' "$OUT" | tail -1 || echo "UNKNOWN")
if echo "$HEALTHY" | grep -qE '健康节点: [0-4]/'; then
  echo "$TS DEGRADED $HEALTHY" >>"$EVID/alerts.log"
fi
# 保留最近 200 份，避免无限增长
ls -1t "$EVID"/health-*.json 2>/dev/null | tail -n +201 | while read -r f; do rm -f "$f"; done
echo "$TS $HEALTHY"
