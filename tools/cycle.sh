#!/bin/sh
# hub 上的一个调度周期:采集+告警 → 心跳核对 → (每小时)IPv6 暴露检查。由 launchd 每 5 分钟调用。
# 每一步独立:前一步失败不影响后一步,但会在日志里留下记录。
set -u
cd "$(dirname "$0")/.." || exit 2

STATE="${FLEET_OPS_STATE:-$HOME/.local/state/fleet-ops}"
mkdir -p "$STATE"
stamp() { date -u +%FT%TZ; }

echo "$(stamp) == collect"
uv run --script tools/collect.py --notify || echo "$(stamp) collect rc=$?"

echo "$(stamp) == heartbeat"
uv run --script tools/heartbeat.py check --notify || echo "$(stamp) heartbeat rc=$?"

# 暴露检查较慢(逐端口、逐探测点),每小时一次即可
marker="$STATE/.v6_exposure.last"
if [ ! -e "$marker" ] || [ -n "$(find "$marker" -mmin +60 2>/dev/null)" ]; then
  echo "$(stamp) == v6_exposure"
  uv run --script tools/v6_exposure.py --notify || echo "$(stamp) v6_exposure rc=$?"
  touch "$marker"
fi
