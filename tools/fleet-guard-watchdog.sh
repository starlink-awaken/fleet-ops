#!/bin/bash
# fleet-guard-watchdog.sh — 守护的守护（P1-3）
#
# 监控自愈守护与关键回执是否正常工作，异常时：
#   1. launchd 守护尝试自动拉起（launchctl kickstart）
#   2. 连续 2 次失败 → 发告警到 alert-sink
#
# 被监控对象：
#   com.local.fleet-net-heal        （每 5 分钟）
#   com.local.fleet-task-audit      （每 30 分钟）
#   com.local.fleet-tailscale-guard （每 5 分钟）
#   com.genesis.grafana-backup      （每日 04:30）
#   sh.brew.grafana                 （常驻）
#   cron 回执新鲜度（无 launchd job，只判新鲜度 + 告警）：
#     i9-forensics-health（每 10 分钟）、monitoring-scripts-drift（每日）、
#     lxc-obs-nas-backup（每日）、tsdb-backup（每日 05:10，TSDB 备份回执）、
#     lxc-nas-restore-drill（每日恢复演练回执）
set -uo pipefail

DRY_RUN=0
[ "${1:-}" = "--dry-run" ] && DRY_RUN=1
LAUNCHCTL_BIN="${GW_LAUNCHCTL_BIN:-launchctl}"
CURL_BIN="${GW_CURL_BIN:-curl}"
LOG="${GW_LOG:-$HOME/.local/state/fleet-ops/guard-watchdog.jsonl}"
STATE="${GW_STATE:-$HOME/.local/state/fleet-ops/guard-watchdog.state}"
mkdir -p "$(dirname "$LOG")"
ts() { date -u +%Y-%m-%dT%H:%M:%SZ; }
emit() { local extra=""; [ "$DRY_RUN" -eq 1 ] && extra=',"dry_run":true'; echo "{\"ts\":\"$(ts)\",$2$extra}" >> "$LOG"; }

# 判据：最近一次产出时间距现在不超过 (周期 × 3)
MAX_AGE_NETHEAL=1200      # 20 分钟（周期 5 分钟）
MAX_AGE_TASKAUDIT=6000    # 100 分钟（周期 30 分钟）
MAX_AGE_TSGUARD=1200      # 20 分钟
MAX_AGE_BACKUP=108000     # 30 小时（周期 24 小时，容忍一次漏跑）
MAX_AGE_I9FORENSICS=1800  # 30 分钟（周期 10 分钟 ×3）

age_of() {
  local f="$1"
  [ -f "$f" ] || { echo 999999; return; }
  local line last
  line=$(grep -E '"(ts|checked_at)"' "$f" 2>/dev/null | tail -n 1)
  last=$(printf '%s\n' "$line" | sed -n 's/.*"ts"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')
  [ -z "$last" ] && last=$(printf '%s\n' "$line" | sed -n 's/.*"checked_at"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')
  [ -z "$last" ] && { echo 999999; return; }
  local t
  t=$(python3 -c "
from datetime import datetime, timezone
import sys
raw = sys.argv[1].strip()
try:
    dt = datetime.fromisoformat(raw.replace('Z', '+00:00'))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    print(int(dt.timestamp()))
except ValueError:
    for fmt in ('%Y%m%dT%H%M%SZ',):
        try:
            print(int(datetime.strptime(raw, fmt).replace(tzinfo=timezone.utc).timestamp())); break
        except ValueError:
            pass
" "$last" 2>/dev/null)
  [ -z "$t" ] && { echo 999999; return; }
  echo $(( $(date +%s) - t ))
}

# 语义轮校验：最后一轮（最新 ts 分组）不能是 discover_empty / skip_round / checked=0 空转轮。
# 防止「回执时间戳很新、但每轮都在跳过或零检查」仍被判 ok。
round_semantic_ok() {
  local file="$1"
  [ -f "$file" ] || return 1
  python3 - "$file" <<'PYEOF'
import json, sys
lines = open(sys.argv[1], errors="ignore").read().splitlines()[-300:]
parsed = []
for l in lines:
    try:
        obj = json.loads(l)
        if isinstance(obj, dict) and "ts" in obj:
            parsed.append(obj)
    except Exception:
        pass
if not parsed:
    sys.exit(1)
last_ts = max(str(o.get("ts")) for o in parsed)
last_group = [o for o in parsed if str(o.get("ts")) == last_ts]
for o in last_group:
    if str(o.get("status") or "") == "discover_empty" or str(o.get("action") or "") == "skip_round":
        sys.exit(1)
for s in last_group:
    if str(s.get("node")) == "_summary":
        c = s.get("checked")
        if c is not None:
            try:
                if int(c) == 0:
                    sys.exit(1)
            except Exception:
                pass
work_rows = [o for o in last_group if str(o.get("node")) not in ("_guard", "_summary", "_alert", "_resolve")]
if not work_rows:
    sys.exit(1)
sys.exit(0)
PYEOF
}

check() {
  local name="$1" file="$2" maxage="$3" label="$4" mode="${5:-age}"
  local age sem_ok=1
  age=$(age_of "$file")
  if [ "$mode" = "round" ]; then
    round_semantic_ok "$file" || sem_ok=0
  fi

  if [ "$age" -le "$maxage" ] && [ "$sem_ok" -eq 1 ]; then
    emit "$name" "\"node\":\"$name\",\"status\":\"ok\",\"age_sec\":$age,\"sem_ok\":1"
    # 重置失败计数
    sed -i '' "/^$name=/d" "$STATE" 2>/dev/null || true
    return 0
  fi

  # 陈旧或空转轮 → 记失败计数并尝试 kickstart
  local fails=0
  fails=$(grep "^$name=" "$STATE" 2>/dev/null | cut -d= -f2 || echo 0)
  fails=$((fails + 1))
  echo "$name=$fails" > /tmp/.gw.$$
  grep -v "^$name=" "$STATE" 2>/dev/null >> /tmp/.gw.$$ || true
  mv /tmp/.gw.$$ "$STATE"

  if [ "$DRY_RUN" -eq 1 ]; then
    emit "$name" "\"node\":\"$name\",\"status\":\"would_recover\",\"age\":$age,\"sem_ok\":$sem_ok,\"fails\":$fails"
    return 1
  fi

  "$LAUNCHCTL_BIN" kickstart -k "gui/$(id -u)/$label" >/dev/null 2>&1 || \
    "$LAUNCHCTL_BIN" kickstart "gui/$(id -u)/$label" >/dev/null 2>&1 || true
  sleep 8

  # 复查
  local age2 sem2=1
  age2=$(age_of "$file")
  if [ "$mode" = "round" ]; then
    round_semantic_ok "$file" || sem2=0
  fi
  if [ "$age2" -le "$maxage" ] && [ "$sem2" -eq 1 ]; then
    emit "$name" "\"node\":\"$name\",\"status\":\"recovered\",\"age_before\":$age,\"age_after\":$age2"
    sed -i '' "/^$name=/d" "$STATE" 2>/dev/null || true
    return 1
  fi

  # 仍未恢复
  if [ "$fails" -ge 2 ]; then
    emit "$name" "\"node\":\"$name\",\"status\":\"alerting\",\"consecutive_fails\":$fails,\"age\":$age,\"sem_ok\":$sem2"
    send_alert "$name" "$age"
  else
    emit "$name" "\"node\":\"$name\",\"status\":\"stale\",\"age\":$age,\"fails\":$fails,\"sem_ok\":$sem2"
  fi
  return 2
}

# cron 驱动的回执（无 launchd job 可 kickstart）：判新鲜度 + 结果语义（ok=false、status=failed/error/dry-run-ok 或 dry_run=true 均算语义失败），连续 2 次异常才告警。
# 支持回执行以 "ts" 或 "checked_at" 作为时间戳字段。
check_cron_receipt() {
  local name="$1" file="$2" maxage="$3" age fails sem
  age=$(age_of "$file")
  # 内容判据：回执最后一行若是含布尔 "ok" 字段的 JSON 对象且为 false，说明定时任务跑通了但结果失败。
  sem=$(python3 - "$file" <<'PYEOF'
import json, sys
try:
    lines = open(sys.argv[1], errors="ignore").read().splitlines()
except OSError:
    lines = []
found = None
for line in reversed(lines[-50:]):
    try:
        obj = json.loads(line)
    except Exception:
        continue
    if isinstance(obj, dict):
        found = obj
        break
bad_status = ("failed", "error", "dry-run-ok")
bad = False
if found is not None:
    if found.get("ok") is False or found.get("dry_run") is True:
        bad = True
    elif str(found.get("status") or "") in bad_status:
        bad = True
print(0 if bad else 1)
PYEOF
)
  [ -z "$sem" ] && sem=1

  if [ "$age" -le "$maxage" ] && [ "$sem" -eq 1 ]; then
    emit "$name" "\"node\":\"$name\",\"status\":\"ok\",\"age_sec\":$age,\"sem_ok\":1"
    sed -i '' "/^$name=/d" "$STATE" 2>/dev/null || true
    return 0
  fi

  fails=$(grep "^$name=" "$STATE" 2>/dev/null | cut -d= -f2 || echo 0)
  fails=$((fails + 1))
  echo "$name=$fails" > /tmp/.gw.$$
  grep -v "^$name=" "$STATE" 2>/dev/null >> /tmp/.gw.$$ || true
  mv /tmp/.gw.$$ "$STATE"

  if [ "$DRY_RUN" -eq 1 ]; then
    emit "$name" "\"node\":\"$name\",\"status\":\"would_alert\",\"age\":$age,\"sem_ok\":$sem,\"fails\":$fails"
    return 1
  fi

  if [ "$fails" -ge 2 ]; then
    emit "$name" "\"node\":\"$name\",\"status\":\"alerting\",\"consecutive_fails\":$fails,\"age\":$age,\"sem_ok\":$sem"
    send_alert "$name" "$age"
  else
    emit "$name" "\"node\":\"$name\",\"status\":\"stale\",\"age\":$age,\"sem_ok\":$sem,\"fails\":$fails"
  fi
  return 2
}

send_alert() {
  local name="$1" age="$2"
  [ "$DRY_RUN" -eq 1 ] && return 0
  local sink="http://genesis-alert-sink.starling-lungfish.ts.net:9099/"
  local now end
  now=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  end=$(date -u -v+30M +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -d "+30 minutes" +%Y-%m-%dT%H:%M:%SZ)
  local payload
  payload=$(printf '[{"labels":{"alertname":"GuardWatchdogStale","instance":"%s","severity":"warning","team":"observability","source":"guard-watchdog"},"annotations":{"summary":"自愈守护超过阈值未产出：%s（%d 秒）"},"startsAt":"%s","endsAt":"%s"}]' \
    "$name" "$name" "$age" "$now" "$end")
  "$CURL_BIN" -s -m 10 -X POST -H "Content-Type: application/json" -d "$payload" "$sink" >/dev/null 2>&1 \
    && emit "$name" '"node":"'"$name"'","alert":"sent"'
}

# ---- 常驻服务检查 ----
check_service() {
  local label="$1" name="$2"
  if "$LAUNCHCTL_BIN" list 2>/dev/null | grep -q "$label"; then
    emit "$name" "\"node\":\"$name\",\"status\":\"running\""
  elif [ "$DRY_RUN" -eq 1 ]; then
    emit "$name" "\"node\":\"$name\",\"status\":\"would_recover\""
  else
    "$LAUNCHCTL_BIN" kickstart -k "gui/$(id -u)/$label" >/dev/null 2>&1 || \
      "$LAUNCHCTL_BIN" kickstart "gui/$(id -u)/$label" >/dev/null 2>&1 || true
    sleep 6
    if "$LAUNCHCTL_BIN" list 2>/dev/null | grep -q "$label"; then
      emit "$name" "\"node\":\"$name\",\"status\":\"recovered\""
    else
      emit "$name" "\"node\":\"$name\",\"status\":\"down\""
      send_alert "$name" 999999
    fi
  fi
}

# ---- 本机 tailscale 健康（连续 _guard 检测）----
# 防呆记录（discover_empty）说明 tailscale status 无响应；偶发=DERP 抖动，
# 连续多轮=本机 tailscale 本身故障。判据：最近 30 分钟内 _guard 行数 ≥ 3。
check_tailscale_health() {
  local recent
  recent=$(tail -100 "$HOME/.local/state/fleet-ops/net-heal.jsonl" 2>/dev/null | grep -c '"node":"_guard"' || true)
  recent=$(printf '%s' "$recent" | tr -dc '0-9')
  [ -z "$recent" ] && recent=0
  if [ "$recent" -eq 0 ]; then
    emit "ts-health" '"node":"ts-health","status":"ok","note":"无 _guard 记录，tailscale 正常"'
  elif [ "$recent" -lt 3 ]; then
    emit "ts-health" "\"node\":\"ts-health\",\"status\":\"jitter\",\"guard_rounds\":$recent,\"note\":\"DERP 抖动（<$recent 轮），可接受\""
  else
    emit "ts-health" "\"node\":\"ts-health\",\"status\":\"alerting\",\"guard_rounds\":$recent,\"note\":\"连续 $recent 轮 discover_empty，本机 tailscale 可疑\""
    send_alert "tailscale-health" "$recent"
  fi
}

# ---- 执行 ----
[ -f "$STATE" ] || : > "$STATE"

CHECKED_COUNT=0
run_check() { check "$@"; CHECKED_COUNT=$((CHECKED_COUNT+1)); }
run_check "net-heal"     "$HOME/.local/state/fleet-ops/net-heal.jsonl"      "$MAX_AGE_NETHEAL"   "com.local.fleet-net-heal" round
run_check "task-audit"   "$HOME/.local/state/fleet-ops/task-audit.jsonl"    "$MAX_AGE_TASKAUDIT" "com.local.fleet-task-audit"
run_check "ts-guard"     "$HOME/.local/state/fleet-ops/tailscale-guard.jsonl" "$MAX_AGE_TSGUARD" "com.local.fleet-tailscale-guard" round
run_check "grafana-backup" "$HOME/.local/state/grafana-backup/backup.jsonl" "$MAX_AGE_BACKUP"    "com.genesis.grafana-backup"
run_check "backup-verify" "$HOME/.local/state/fleet-ops/backup-verify.jsonl" "$MAX_AGE_BACKUP"  "com.genesis.backup-verify"
run_check "offsite-verify" "$HOME/.local/state/fleet-ops/offsite-verify.jsonl" "$MAX_AGE_BACKUP" "com.genesis.offsite-verify"
CHECKED_COUNT=$((CHECKED_COUNT+1)); check_cron_receipt "i9-forensics-health" "$HOME/.local/state/fleet-ops/i9-forensics-health.jsonl" "$MAX_AGE_I9FORENSICS"
CHECKED_COUNT=$((CHECKED_COUNT+1)); check_cron_receipt "scripts-drift" "$HOME/.local/state/fleet-ops/monitoring-scripts-drift.jsonl" "$MAX_AGE_BACKUP"
CHECKED_COUNT=$((CHECKED_COUNT+1)); check_cron_receipt "lxc-nas-backup" "$HOME/.local/state/fleet-ops/lxc-obs-nas-backup.jsonl" "$MAX_AGE_BACKUP"
CHECKED_COUNT=$((CHECKED_COUNT+1)); check_cron_receipt "tsdb-backup" "$HOME/.local/state/prometheus-backup/backup.jsonl" "$MAX_AGE_BACKUP"
CHECKED_COUNT=$((CHECKED_COUNT+1)); check_cron_receipt "lxc-nas-restore-drill" "$HOME/.local/state/fleet-ops/lxc-obs-nas-restore-drill.jsonl" "$MAX_AGE_BACKUP"
CHECKED_COUNT=$((CHECKED_COUNT+1)); check_service "sh.brew.grafana" "grafana"
CHECKED_COUNT=$((CHECKED_COUNT+1)); check_tailscale_health

echo "{\"ts\":\"$(ts)\",\"node\":\"_summary\",\"checked\":$CHECKED_COUNT}" >> "$LOG"
echo "guard-watchdog: $CHECKED_COUNT 项检查完成$([ "$DRY_RUN" -eq 1 ] && echo ' (dry-run)')"
exit 0