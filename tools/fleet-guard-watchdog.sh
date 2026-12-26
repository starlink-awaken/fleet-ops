#!/bin/bash
# fleet-guard-watchdog.sh — 守护的守护（P1-3）
#
# 监控三个自愈守护是否正常工作，异常时：
#   1. 尝试自动拉起（launchctl kickstart）
#   2. 连续 2 次失败 → 发告警到 alert-sink
#
# 被监控对象：
#   com.local.fleet-net-heal        （每 5 分钟）
#   com.local.fleet-task-audit      （每 30 分钟）
#   com.local.fleet-tailscale-guard （每 5 分钟）
#   com.genesis.grafana-backup      （每日 04:30）
#   sh.brew.grafana                 （常驻）
set -uo pipefail

LOG="$HOME/.local/state/fleet-ops/guard-watchdog.jsonl"
STATE="$HOME/.local/state/fleet-ops/guard-watchdog.state"
mkdir -p "$(dirname "$LOG")"
ts() { date -u +%Y-%m-%dT%H:%M:%SZ; }
emit() { echo "{\"ts\":\"$(ts)\",$2}" >> "$LOG"; }

# 判据：最近一次产出时间距现在不超过 (周期 × 3)
MAX_AGE_NETHEAL=1200      # 20 分钟（周期 5 分钟）
MAX_AGE_TASKAUDIT=6000    # 100 分钟（周期 30 分钟）
MAX_AGE_TSGUARD=1200      # 20 分钟
MAX_AGE_BACKUP=108000     # 30 小时（周期 24 小时，容忍一次漏跑）

age_of() {
  local f="$1"
  [ -f "$f" ] || { echo 999999; return; }
  local last
  last=$(tail -1 "$f" 2>/dev/null | sed -n 's/.*"ts":"\([^"]*\)".*/\1/p')
  [ -z "$last" ] && { echo 999999; return; }
  # 统一用 python 解析，兼容两种格式：
  #   2026-12-25T05:56:11Z  （ISO8601，fleet-ops 各守护）
  #   20261225T055649Z      （紧凑，grafana-backup）
  local t
  t=$(python3 -c "
from datetime import datetime,timezone
import sys
raw=sys.argv[1]
for fmt in ('%Y-%m-%dT%H:%M:%SZ','%Y%m%dT%H%M%SZ'):
    try:
        print(int(datetime.strptime(raw,fmt).replace(tzinfo=timezone.utc).timestamp())); break
    except ValueError:
        continue
" "$last" 2>/dev/null)
  [ -z "$t" ] && { echo 999999; return; }
  echo $(( $(date +%s) - t ))
}

check() {
  local name="$1" file="$2" maxage="$3" label="$4"
  local age
  age=$(age_of "$file")

  if [ "$age" -le "$maxage" ]; then
    emit "$name" "\"node\":\"$name\",\"status\":\"ok\",\"age_sec\":$age"
    # 重置失败计数
    sed -i '' "/^$name=/d" "$STATE" 2>/dev/null || true
    return 0
  fi

  # 陈旧 → 尝试 kickstart
  local fails=0
  fails=$(grep "^$name=" "$STATE" 2>/dev/null | cut -d= -f2 || echo 0)
  fails=$((fails + 1))
  echo "$name=$fails" > /tmp/.gw.$$
  grep -v "^$name=" "$STATE" 2>/dev/null >> /tmp/.gw.$$ || true
  mv /tmp/.gw.$$ "$STATE"

  launchctl kickstart -k "gui/$(id -u)/$label" >/dev/null 2>&1 || \
    launchctl kickstart "gui/$(id -u)/$label" >/dev/null 2>&1 || true
  sleep 8

  # 复查
  local age2
  age2=$(age_of "$file")
  if [ "$age2" -le "$maxage" ]; then
    emit "$name" "\"node\":\"$name\",\"status\":\"recovered\",\"age_before\":$age,\"age_after\":$age2"
    sed -i '' "/^$name=/d" "$STATE" 2>/dev/null || true
    return 1
  fi

  # 仍未恢复
  if [ "$fails" -ge 2 ]; then
    emit "$name" "\"node\":\"$name\",\"status\":\"alerting\",\"consecutive_fails\":$fails,\"age\":$age"
    send_alert "$name" "$age"
  else
    emit "$name" "\"node\":\"$name\",\"status\":\"stale\",\"age\":$age,\"fails\":$fails"
  fi
  return 2
}

send_alert() {
  local name="$1" age="$2"
  local sink="http://genesis-alert-sink.starling-lungfish.ts.net:9099/"
  local now end
  now=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  end=$(date -u -v+30M +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -d "+30 minutes" +%Y-%m-%dT%H:%M:%SZ)
  local payload
  payload=$(printf '[{"labels":{"alertname":"GuardWatchdogStale","instance":"%s","severity":"warning","team":"observability","source":"guard-watchdog"},"annotations":{"summary":"自愈守护超过阈值未产出：%s（%d 秒）"},"startsAt":"%s","endsAt":"%s"}]' \
    "$name" "$name" "$age" "$now" "$end")
  curl -s -m 10 -X POST -H "Content-Type: application/json" -d "$payload" "$sink" >/dev/null 2>&1 \
    && emit "$name" '"node":"'"$name"'","alert":"sent"'
}

# ---- 常驻服务检查 ----
check_service() {
  local label="$1" name="$2"
  if launchctl list 2>/dev/null | grep -q "$label"; then
    emit "$name" "\"node\":\"$name\",\"status\":\"running\""
  else
    launchctl kickstart -k "gui/$(id -u)/$label" >/dev/null 2>&1 || \
      launchctl kickstart "gui/$(id -u)/$label" >/dev/null 2>&1 || true
    sleep 6
    if launchctl list 2>/dev/null | grep -q "$label"; then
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
  local guard_count
  guard_count=$(grep -c '"_guard"' "$HOME/.local/state/fleet-ops/net-heal.jsonl" 2>/dev/null || echo 0)
  # 只统计最近 30 分钟内的（grep 时间戳代价高，简化：统计文件末 100 行）
  local recent
  recent=$(tail -100 "$HOME/.local/state/fleet-ops/net-heal.jsonl" 2>/dev/null | grep -c '"node":"_guard"' || echo 0)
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

check "net-heal"     "$HOME/.local/state/fleet-ops/net-heal.jsonl"      "$MAX_AGE_NETHEAL"   "com.local.fleet-net-heal"
check "task-audit"   "$HOME/.local/state/fleet-ops/task-audit.jsonl"    "$MAX_AGE_TASKAUDIT" "com.local.fleet-task-audit"
check "ts-guard"     "$HOME/.local/state/fleet-ops/tailscale-guard.jsonl" "$MAX_AGE_TSGUARD" "com.local.fleet-tailscale-guard"
check "grafana-backup" "$HOME/.local/state/grafana-backup/backup.jsonl" "$MAX_AGE_BACKUP"    "com.genesis.grafana-backup"
check_service "sh.brew.grafana" "grafana"
check_tailscale_health

echo "{\"ts\":\"$(ts)\",\"node\":\"_summary\",\"checked\":6}" >> "$LOG"
echo "guard-watchdog: 6 项检查完成"
exit 0