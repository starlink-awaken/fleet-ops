#!/bin/bash
# fleet-service-probe.sh — 服务探测器常驻启动脚本
# 由 LaunchAgent 每 60 秒探测一次（内部自持 HTTP 服务）
set -uo pipefail
SCRIPT="$HOME/Project/fleet-ops/tools/fleet_service_probe.py"
PIDFILE="$HOME/.local/state/fleet-ops/service-probe.pid"
LOG="$HOME/.local/state/fleet-ops/service-probe.log"
mkdir -p "$(dirname "$PIDFILE")"

# 已在跑则退出
if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
  exit 0
fi

nohup /usr/bin/python3 "$SCRIPT" --port 9200 --interval 60 >> "$LOG" 2>&1 &
echo $! > "$PIDFILE"
sleep 2
if kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
  echo "service-probe started PID=$(cat "$PIDFILE")"
else
  echo "service-probe FAILED"
  exit 1
fi