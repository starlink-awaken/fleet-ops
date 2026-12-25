#!/bin/bash
# fleet-tailscale-guard.sh — 全网 tailscaled 守护（LAN 优先 + 自动恢复）
#
# 设计要点：
#   1. tailnet 断了自己也要能恢复 → 恢复通道必须走 LAN（经跳板），不能依赖 tailnet
#   2. 检测：LAN SSH → node_exporter → tailscale ping（三级）
#   3. 恢复：免密 sudoers（launchctl bootstrap + kickstart），双标签兼容
# 覆盖：MBP + 四台 Mac
set -uo pipefail

CHANGE_LOG="$HOME/Project/fleet-ops/tools/fleet-change-log.sh"
chlog() { [ -x "$CHANGE_LOG" ] && "$CHANGE_LOG" record "$@" >/dev/null 2>&1 || true; }

LOG="$HOME/.local/state/fleet-ops/tailscale-guard.jsonl"
mkdir -p "$(dirname "$LOG")"
ts() { date -u +%Y-%m-%dT%H:%M:%SZ; }
emit() { echo "{\"ts\":\"$(ts)\",$2}" >> "$LOG"; }
KEY="$HOME/.ssh/id_ed25519"
JUMP="xiamingxing@100.124.50.75"

# 节点表：name|tailnet_ip|lan_ip|jump(可空)
NODES=(
  "unit-mac-02|100.124.50.75|192.168.77.200|"
  "unit-mac-01|100.85.78.34|192.168.77.202|xiamingxing@100.124.50.75"
  "unit-mac-03|100.93.88.38|192.168.77.203|xiamingxing@100.124.50.75"
  "unit-mac-04|100.106.3.109|192.168.77.204|xiamingxing@100.124.50.75"
)

# 尝试两种通道 SSH，成功返回 0
try_ssh() {
  local ip="$1" jump="$2" cmd="$3"
  local opts=(-o BatchMode=yes -o ConnectTimeout=12 -o StrictHostKeyChecking=no -o IdentitiesOnly=yes -i "$KEY")
  if [ -n "$jump" ]; then
    opts+=(-o "ProxyCommand=ssh -o BatchMode=yes -o ConnectTimeout=10 -W %h:%p $jump")
  fi
  ssh "${opts[@]}" "xiamingxing@$ip" "$cmd" 2>/dev/null
}

check_node() {
  local name="$1" tnet="$2" lan="$3" jump="$4"
  local probe="pgrep -x tailscaled >/dev/null && echo RUNNING || echo STOPPED"

  # --- 1. 通道选择：LAN 优先（tailnet 断时仍可用）---
  local out="" ch="" ok=0
  if [ -n "$lan" ]; then
    out=$(try_ssh "$lan" "$jump" "$probe")
    [ -n "$out" ] && { ch="lan"; ok=1; }
  fi
  if [ $ok -eq 0 ]; then
    out=$(try_ssh "$tnet" "" "$probe")
    [ -n "$out" ] && { ch="tailnet"; ok=1; }
  fi

  # --- 2. 两通道都不通：用 node_exporter 判活 ---
  if [ $ok -eq 0 ]; then
    if curl -s -m 8 -o /dev/null "http://$tnet:9100/metrics" 2>/dev/null; then
      emit "$name" "\"node\":\"$name\",\"status\":\"up\",\"note\":\"both-ssh-down-node-up\""
      return 0
    fi
    emit "$name" "\"node\":\"$name\",\"status\":\"unreachable\""
    return 2
  fi

  # --- 3. 进程在跑 ---
  if [ "$out" = "RUNNING" ]; then
    emit "$name" "\"node\":\"$name\",\"status\":\"up\",\"channel\":\"$ch\""
    return 0
  fi

  # --- 4. 进程停止 → 免密恢复（走已通的通道）---
  local recover_ip="$tnet" recover_jump=""
  [ "$ch" = "lan" ] && { recover_ip="$lan"; recover_jump="$jump"; }

  local r
  r=$(try_ssh "$recover_ip" "$recover_jump" 'bash -s' <<'REMOTE'
set -u
for label in com.tailscale.tailscaled sh.brew.tailscale; do
  plist="/Library/LaunchDaemons/$label.plist"
  [ -f "$plist" ] || continue
  sudo -n /bin/launchctl bootstrap system "$plist" 2>/dev/null
  sleep 1
  sudo -n /bin/launchctl kickstart -k "system/$label" 2>/dev/null
  sleep 6
  pgrep -x tailscaled >/dev/null && { echo RECOVERED; exit 0; }
done
echo FAILED
REMOTE
)
  case "$r" in
    *RECOVERED*)
      emit "$name" "\"node\":\"$name\",\"status\":\"recovered\",\"channel\":\"$ch\",\"action\":\"launchctl-kickstart\""
    chlog tailscale-guard recover "tailscaled 自动恢复" "$name via $ch"
      return 1 ;;
  esac
  emit "$name" "\"node\":\"$name\",\"status\":\"failed\",\"channel\":\"$ch\""
  return 2
}

# ---- MBP 本机 ----
if pgrep -x tailscaled >/dev/null 2>&1; then
  emit "mbp" '"node":"mbp","status":"up","scope":"local"'
else
  recovered=0
  for label in com.tailscale.tailscaled sh.brew.tailscale; do
    plist="/Library/LaunchDaemons/$label.plist"
    [ -f "$plist" ] || continue
    sudo -n /bin/launchctl bootstrap system "$plist" >/dev/null 2>&1
    sleep 1
    sudo -n /bin/launchctl kickstart -k "system/$label" >/dev/null 2>&1
    sleep 6
    if pgrep -x tailscaled >/dev/null 2>&1; then recovered=1; break; fi
  done
  if [ $recovered -eq 1 ]; then
    emit "mbp" '"node":"mbp","status":"recovered","scope":"local"'
  else
    emit "mbp" '"node":"mbp","status":"failed","scope":"local"'
  fi
fi

# ---- 四台 Mac ----
for entry in "${NODES[@]}"; do
  IFS='|' read -r name tnet lan jump <<< "$entry"
  check_node "$name" "$tnet" "$lan" "$jump"
done

echo "{\"ts\":\"$(ts)\",\"node\":\"_summary\",\"checked\":5}" >> "$LOG"
echo "tailscale-guard: 5 节点检查完成"
exit 0
