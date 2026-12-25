#!/bin/bash
# fleet-tailscale-guard.sh — 全网 tailscaled 守护
# 检测 tailscaled 是否运行；未运行则尝试恢复（用户域 launchctl kickstart，失败则记录告警）
# 覆盖：MBP + 四台 Mac（mac-01/02/03/04）
# 设计：只拉起 tailscaled，不改 serve 配置、不改防火墙
set -uo pipefail

LOG="$HOME/.local/state/fleet-ops/tailscale-guard.jsonl"
mkdir -p "$(dirname "$LOG")"
ts() { date -u +%Y-%m-%dT%H:%M:%SZ; }
emit() { echo "{\"ts\":\"$(ts)\",$2}" >> "$LOG"; }

# MBP 本机
check_local() {
  local name="$1" sock="$2"
  if pgrep -x tailscaled >/dev/null 2>&1; then
    emit "$name" '"node":"'"$name"'","status":"up","scope":"local"'
    return 0
  fi
  # 尝试用户域恢复
  launchctl kickstart -k "gui/$(id -u)/com.tailscale.tailscaled" >/dev/null 2>&1 || \
    launchctl kickstart "gui/$(id -u)/com.tailscale.tailscaled" >/dev/null 2>&1 || true
  sleep 5
  if pgrep -x tailscaled >/dev/null 2>&1; then
    emit "$name" '"node":"'"$name"'","status":"recovered","scope":"local"'
    return 0
  fi
  emit "$name" '"node":"'"$name"'","status":"failed","scope":"local"'
  return 1
}

# 远端 Mac（经跳板）
check_remote() {
  local name="$1" ip="$2" jump="$3"
  local sock="/var/run/tailscale.brew.sock"
  local out
  out=$(ssh -o BatchMode=yes -o ConnectTimeout=15 -o StrictHostKeyChecking=no \
        -o IdentitiesOnly=yes -i "$HOME/.ssh/id_ed25519" \
        ${jump:+-o "ProxyCommand=ssh -o BatchMode=yes -o ConnectTimeout=10 -W %h:%p $jump"} \
        "xiamingxing@$ip" "pgrep -x tailscaled >/dev/null && echo RUNNING || echo STOPPED" 2>/dev/null)
  rc=$?
  if [ $rc -ne 0 ]; then
    # SSH 层失败（DERP 抖动）≠ 进程停止。
    # 二次判据：node_exporter 抓取（与 Prometheus 同源，最可靠）
    if curl -s -m 8 -o /dev/null "http://$ip:9100/metrics" 2>/dev/null; then
      emit "$name" '"node":"'"$name"'","status":"up","scope":"remote","note":"ssh-flaky-node-up"'
      return 0
    fi
    # 三次判据：tailscale ping（首次 DERP 建连可能超时，重试 2 次）
    for i in 1 2; do
      tailscale ping -c 1 --timeout=10s "$ip" >/dev/null 2>&1 && {
        emit "$name" '"node":"'"$name"'","status":"up","scope":"remote","note":"ssh-flaky-tailnet-ok"'
        return 0
      }
      sleep 2
    done
    emit "$name" '"node":"'"$name"'","status":"unreachable","scope":"remote"'
    return 1
  fi
  case "$out" in
    RUNNING) emit "$name" '"node":"'"$name"'","status":"up","scope":"remote"'; return 0 ;;
  esac
  # 尝试恢复（用户域 launchctl，多数节点 tailscaled 是系统域需 sudo，这里先试无密码路径）
  ssh -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=no \
      -o IdentitiesOnly=yes -i "$HOME/.ssh/id_ed25519" \
      ${jump:+-o "ProxyCommand=ssh -o BatchMode=yes -o ConnectTimeout=8 -W %h:%p $jump"} \
      "xiamingxing@$ip" 'launchctl kickstart -k "gui/$(id -u)/com.tailscale.tailscaled" 2>/dev/null; launchctl kickstart "gui/$(id -u)/com.tailscale.tailscaled" 2>/dev/null; true' >/dev/null 2>&1
  sleep 6
  out=$(ssh -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=no \
        -o IdentitiesOnly=yes -i "$HOME/.ssh/id_ed25519" \
        ${jump:+-o "ProxyCommand=ssh -o BatchMode=yes -o ConnectTimeout=8 -W %h:%p $jump"} \
        "xiamingxing@$ip" "pgrep -x tailscaled >/dev/null && echo RUNNING || echo STOPPED" 2>/dev/null)
  if [ "$out" = "RUNNING" ]; then
    emit "$name" '"node":"'"$name"'","status":"recovered","scope":"remote"'
    return 0
  fi
  emit "$name" '"node":"'"$name"'","status":"stopped_needs_sudo","scope":"remote"'
  return 1
}

# ---- 执行 ----
check_local "mbp" "/var/run/tailscale.brew.sock"

# 四台 Mac：mac-02 是跳板（直连），其余经 mac-02
check_remote "unit-mac-02" "100.124.50.75" ""
check_remote "unit-mac-01" "100.85.78.34" "xiamingxing@100.124.50.75"
check_remote "unit-mac-03" "100.93.88.38" "xiamingxing@100.124.50.75"
check_remote "unit-mac-04" "100.106.3.109" "xiamingxing@100.124.50.75"

# 汇总
up=$(grep -c '"status":"up"\|"status":"recovered"' "$LOG" 2>/dev/null || echo 0)
echo "{\"ts\":\"$(ts)\",\"node\":\"_summary\",\"checked\":5}" >> "$LOG"
echo "tailscale-guard: 5 节点检查完成"
exit 0