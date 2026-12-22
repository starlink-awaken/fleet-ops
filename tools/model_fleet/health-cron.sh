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

# 自动自愈：探测各节点 LM Studio API，掉线则 lms server start（append-only 留痕）。
# 2026-12-16：u01 曾掉线靠人工恢复，补此步实现真正自动拉起。
bash "$ROOT/tools/model_fleet/autoheal-lm.sh" >/dev/null 2>&1 || true

# 只读对账：SSOT 冷/温备缺口（不做写入）
GAPS_OUT="$EVID/gaps-$TS.json"
python3 tools/model_fleet/fleet.py gaps --json >"$GAPS_OUT" 2>&1 || true
MC=$(python3 -c "import json; d=json.load(open('$GAPS_OUT')); print(d.get('total',0))" 2>/dev/null || echo 0)
MISS_COLD=$(python3 -c "import json; d=json.load(open('$GAPS_OUT')); print(len(d.get('missing_cold_unit_nas_01',[])))" 2>/dev/null || echo -1)
MISS_WARM=$(python3 -c "import json; d=json.load(open('$GAPS_OUT')); print(len(d.get('missing_warm_unit_mac_02',[])))" 2>/dev/null || echo -1)
if [ "${MISS_COLD}" != "0" ] || [ "${MISS_WARM}" != "0" ]; then
  echo "$TS GAPS cold_missing=$MISS_COLD warm_missing=$MISS_WARM total=$MC" >>"$EVID/alerts.log"
fi

# 提取健康节点数，异常则写告警标记
HEALTHY=$(grep -o '健康节点: [0-9]*/[0-9]*' "$OUT" | tail -1 || echo "UNKNOWN")
if echo "$HEALTHY" | grep -qE '健康节点: [0-4]/'; then
  echo "$TS DEGRADED $HEALTHY" >>"$EVID/alerts.log"
fi
# 保留最近 200 份，避免无限增长
ls -1t "$EVID"/health-*.json 2>/dev/null | tail -n +201 | while read -r f; do rm -f "$f"; done
ls -1t "$EVID"/gaps-*.json 2>/dev/null | tail -n +201 | while read -r f; do rm -f "$f"; done
echo "$TS $HEALTHY gaps_cold=$MISS_COLD gaps_warm=$MISS_WARM"
