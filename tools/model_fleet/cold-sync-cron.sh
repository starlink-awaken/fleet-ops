#!/bin/bash
# model-fleet 冷备同步定时任务：每晚由 launchd 触发，补增量（幂等，已存在且大小达标跳过）。
# 链路：unit-mac-02 温备主库 → unit-nas-01 外置盘（创造者裁定，不走 X99 中转）。
# append-only 留痕到 evidence/model-fleet/；失败写 alerts.log 交告警链。
set -u
ROOT="/Users/xiamingxing/Project/fleet-ops"
EVID="$ROOT/evidence/model-fleet"
mkdir -p "$EVID"
TS=$(date -u +%Y%m%dT%H%M%SZ)
LOG="$EVID/cold-sync-cron-$TS.log"

cd "$ROOT"
{
  echo "=== COLD-SYNC-CRON START $TS ==="
  bash tools/model_fleet/u02-nas-cold-sync.sh --all --apply 2>&1
  RC=$?
  echo "=== COLD-SYNC-CRON END rc=$RC ==="
} >"$LOG" 2>&1

# 提取权威校验结果（脚本日志末尾 === DONE ok=N fail=M ===）
DONE=$(grep '=== DONE' "$LOG" 2>/dev/null | tail -1 || echo "NO_DONE")
FAIL=$(echo "$DONE" | sed -n 's/.*fail=\([0-9]*\).*/\1/p')
if [ "${FAIL:-0}" != "0" ] || ! grep -q '=== DONE' "$LOG" 2>/dev/null; then
  echo "$TS COLD_SYNC_FAILED $DONE (log: $LOG)" >>"$EVID/alerts.log"
else
  echo "$TS COLD_SYNC_OK $DONE" >>"$EVID/alerts.log"
fi
# 保留最近 60 份同步日志
ls -1t "$EVID"/cold-sync-cron-*.log 2>/dev/null | tail -n +61 | while read -r f; do rm -f "$f"; done
echo "$TS $DONE"
