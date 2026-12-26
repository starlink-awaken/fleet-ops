#!/bin/bash
# fleet-monitor-heal.sh — 监控栈自愈守护（Prometheus + Grafana）
#
# 设计要点：
#   1. 只做「拉起进程」，不改配置、不改防火墙、不 reboot
#   2. pgrep 模式匹配实际启动命令行，避免误判
#   3. 重启后二次验证，确认进程真的起来了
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

GRAF_PATTERN="grafana/bin/grafana server"
GRAF_CMD="/opt/homebrew/opt/grafana/bin/grafana server --config /opt/homebrew/etc/grafana/grafana.ini --homepath /opt/homebrew/opt/grafana/share/grafana --packaging=brew"

heal_prometheus() {
  if pgrep -f "$PROM_PATTERN" >/dev/null 2>&1; then
    emit "prometheus" '"service":"prometheus","status":"up"'
    return 0
  fi
  nohup $PROM_CMD >/dev/null 2>&1 &
  sleep 6
  if pgrep -f "$PROM_PATTERN" >/dev/null 2>&1; then
    emit "prometheus" '"service":"prometheus","status":"restarted"'
    chlog monitor-heal restart "Prometheus 进程不在，自动拉起"
    return 0
  fi
  emit "prometheus" '"service":"prometheus","status":"failed"'
  return 1
}

heal_grafana() {
  if pgrep -f "$GRAF_PATTERN" >/dev/null 2>&1; then
    emit "grafana" '"service":"grafana","status":"up"'
    return 0
  fi
  nohup $GRAF_CMD >/dev/null 2>&1 &
  sleep 6
  if pgrep -f "$GRAF_PATTERN" >/dev/null 2>&1; then
    emit "grafana" '"service":"grafana","status":"restarted"'
    chlog monitor-heal restart "Grafana 进程不在，自动拉起"
    return 0
  fi
  emit "grafana" '"service":"grafana","status":"failed"'
  return 1
}

heal_prometheus
heal_grafana

echo "monitor-heal: 完成"
exit 0
