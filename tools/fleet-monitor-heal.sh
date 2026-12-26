#!/bin/bash
# fleet-monitor-heal.sh — 监控栈自愈守护（Prometheus + Grafana）
#
# 设计要点：
#   1. 只做「拉起进程」，不改配置、不改防火墙、不 reboot
#   2. pgrep 匹配进程 + HTTP 健康检查，避免进程在但不响应的情况
#   3. 重启后二次验证，确认进程和 HTTP 都正常
# 部署：MBP com.genesis.monitor-heal LaunchAgent（每 5 分钟）
set -uo pipefail

LOG_DIR="$HOME/.local/state/fleet-ops"
LOG="$LOG_DIR/monitor-heal.jsonl"
mkdir -p "$LOG_DIR"

CHANGE_LOG="$HOME/Project/fleet-ops/tools/fleet-change-log.sh"
chlog() { [ -x "$CHANGE_LOG" ] && "$CHANGE_LOG" record "$@" >/dev/null 2>&1 || true; }

ts() { date -u +%Y-%m-%dT%H:%M:%SZ; }
emit() { echo "{\"ts\":\"$(ts)\",$2}" >> "$LOG"; }

PROM_PATTERN="prometheus-fleet/prometheus --config.file"
PROM_CMD="/Users/xiamingxing/monitoring/prometheus-fleet/prometheus --config.file=/Users/xiamingxing/monitoring/prometheus-fleet/prometheus.yml --storage.tsdb.path=/Users/xiamingxing/monitoring/prometheus-fleet/data --web.listen-address=127.0.0.1:9091 --storage.tsdb.retention.time=7d"
PROM_HEALTH="http://127.0.0.1:9091/-/healthy"

GRAF_PATTERN="grafana/bin/grafana server"
GRAF_CMD="/opt/homebrew/opt/grafana/bin/grafana server --config /opt/homebrew/etc/grafana/grafana.ini --homepath /opt/homebrew/opt/grafana/share/grafana --packaging=brew"
GRAF_HEALTH="http://127.0.0.1:3300/api/health"

heal_process() {
  local name="$1" pattern="$2" cmd="$3" health_url="$4"

  # 1. 先检查进程是否在运行
  if pgrep -f "$pattern" >/dev/null 2>&1; then
    # 进程在运行，再检查 HTTP 健康
    local http_code
    http_code=$(curl -s -m 5 -o /dev/null -w "%{http_code}" "$health_url" 2>/dev/null || echo "000")
    if [ "$http_code" = "200" ]; then
      emit "$name" "{\"service\":\"$name\",\"status\":\"up\"}"
      return 0
    else
      echo "[$(ts)] $name 进程在运行但 HTTP 返回 $http_code，准备重启" >&2
    fi
  else
    echo "[$(ts)] $name 进程不在运行，准备拉起" >&2
  fi

  # 2. 重启进程
  nohup $cmd >/dev/null 2>&1 &
  sleep 8

  # 3. 二次验证
  if pgrep -f "$pattern" >/dev/null 2>&1; then
    local http_code2
    http_code2=$(curl -s -m 5 -o /dev/null -w "%{http_code}" "$health_url" 2>/dev/null || echo "000")
    if [ "$http_code2" = "200" ]; then
      emit "$name" "{\"service\":\"$name\",\"status\":\"restarted\"}"
      chlog monitor-heal restart "$name 进程不在或 HTTP 不响应，自动拉起"
      return 0
    else
      echo "[$(ts)] $name 重启后进程在运行但 HTTP 返回 $http_code2" >&2
    fi
  fi

  emit "$name" "{\"service\":\"$name\",\"status\":\"failed\"}"
  return 1
}

heal_prometheus() {
  heal_process "prometheus" "$PROM_PATTERN" "$PROM_CMD" "$PROM_HEALTH"
}

heal_grafana() {
  heal_process "grafana" "$GRAF_PATTERN" "$GRAF_CMD" "$GRAF_HEALTH"
}

heal_prometheus
heal_grafana

echo "monitor-heal: 完成"
exit 0
