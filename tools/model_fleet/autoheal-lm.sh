#!/bin/bash
# model-fleet LM Studio API 自动自愈：探测各节点 1234 端口，掉线则 lms server start。
# 由 health-cron.sh 每 600s 调用；只在本机(MID)通过 SSH 操作远端，append-only 留痕。
set -u
ROOT="/Users/xiamingxing/Project/fleet-ops"
EVID="$ROOT/evidence/model-fleet"
mkdir -p "$EVID"
LOG="$EVID/autoheal.log"
TS=$(date -u +%Y%m%dT%H%M%SZ)

# 节点 LAN 地址（inventory 实测，2026-12-16）
declare -A NODES=(
  [unit-mac-01]=192.168.77.202
  [unit-mac-02]=192.168.77.200
  [unit-mac-03]=192.168.77.203
  [unit-mac-04]=192.168.77.204
)

for name in unit-mac-01 unit-mac-02 unit-mac-03 unit-mac-04; do
  ip=${NODES[$name]}
  # 探测 API（SSH 内 curl，避免跨机网络差异）
  code=$(ssh -o BatchMode=yes -o ConnectTimeout=6 -F /dev/null \
    -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
    xiamingxing@"$ip" \
    'curl -s -o /dev/null -w "%{http_code}" --max-time 4 http://127.0.0.1:1234/api/v1/models 2>/dev/null' 2>/dev/null)

  if [ "$code" = "200" ]; then
    echo "$TS $name API=200 OK" >>"$LOG"
    continue
  fi

  echo "$TS $name API=$code DOWN -> attempting lms server start" >>"$LOG"
  out=$(ssh -o BatchMode=yes -o ConnectTimeout=8 -F /dev/null \
    -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
    xiamingxing@"$ip" \
    '~/.lmstudio/bin/lms server start 2>&1 | head -3' 2>/dev/null)

  sleep 2
  code2=$(ssh -o BatchMode=yes -o ConnectTimeout=6 -F /dev/null \
    -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
    xiamingxing@"$ip" \
    'curl -s -o /dev/null -w "%{http_code}" --max-time 4 http://127.0.0.1:1234/api/v1/models 2>/dev/null' 2>/dev/null)
  if [ "$code2" = "200" ]; then
    echo "$TS $name HEALED API=200 ($out)" >>"$LOG"
  else
    echo "$TS $name HEAL_FAILED API=$code2 ($out)" >>"$LOG"
  fi
done
echo "$TS autoheal done"
