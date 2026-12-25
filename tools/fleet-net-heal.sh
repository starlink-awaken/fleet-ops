#!/bin/bash
# fleet-net-heal.sh — 网络自愈守护（阶段 4）
# 功能：
#   1. 逐节点探测 node_exporter（直接抓取 9100）
#   2. 失败时经跳板 SSH 检查并重启僵死 node_exporter（nohup 拉起）
#   3. 结果写 JSONL 证据 + 异常发 Prometheus Alertmanager（P2 warning）
# 边界：只重启 node_exporter 进程，不 reboot、不改防火墙、不动其他服务
# 部署：MBP com.local.fleet-net-heal LaunchAgent（每 5 分钟）

set -u
LOG_DIR="$HOME/.local/state/fleet-ops"
EVIDENCE="$LOG_DIR/net-heal.jsonl"
LAST_FAILED_FILE="$LOG_DIR/.net-heal-last-failed"
ALERT_URL="http://100.75.140.191:9093/api/v2/alerts"
CRED_U_FILE="$HOME/.config/genesis/prometheus-am.username"
CRED_P_FILE="$HOME/.config/genesis/prometheus-am.password"

# 节点清单: name|tailnet_ip|ssh_user（只列已授 SSH 的 Linux 节点；compute-i9-01 主机离线不列）
NODES=(
  "bot-01|100.99.63.14|root"
  "bot-02|100.82.35.75|root"
  "bot-03|100.105.254.65|root"
  "bot-04|100.107.14.44|root"
  "bot-05|100.71.54.25|root"
  "bot-06|100.75.196.93|root"
  "bot-07|100.68.58.50|root"
  "bot-08|100.84.1.123|root"
  "infra-ops-01|100.111.221.105|ops"
  "exec-host-01|100.100.39.106|root"
  "285h-01|100.101.117.120|root"
  "285h-02|100.110.196.119|root"
  "285h-03|100.115.136.50|root"
  "infra-net-01|100.127.82.84|ops"
)

# 跳板（直连失败时依次尝试）
JUMPS=("root@100.99.63.14" "root@100.100.39.106")

ts() { date -u +%Y-%m-%dT%H:%M:%SZ; }
emit() { echo "{\"ts\":\"$(ts)\",$2,\"node\":\"$1\"}" >> "$EVIDENCE"; }

heal_node() {
  local name="$1" ip="$2" user="$3"
  # 1) 直接抓取探测
  if curl -s -m 8 "http://$ip:9100/metrics" >/dev/null 2>&1; then
    emit "$name" '"status":"up"'
    return 0
  fi
  # 2) 经本机 SSH 检查并重启（本机对全部节点有免密）
  #    pgrep -x 精确匹配进程名，避免 ssh 自身命令行里含 node_exporter 字样而误判
  if ssh -o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new "$user@$ip" \
      'pgrep -x node_exporter >/dev/null 2>&1 || pgrep -f /prometheus-node-exporter >/dev/null 2>&1 || pgrep -x prometheus-node >/dev/null 2>&1' 2>/dev/null; then
    # 进程在但 9100 不可达：网络路径抖动，不动作（记录 waiting_network）
    emit "$name" '"status":"waiting_network"'
    return 0
  fi
  # 3) 进程死：重启 node_exporter
  local out
  out=$(ssh -o BatchMode=yes -o ConnectTimeout=8 "$user@$ip" \
    'nohup /usr/bin/prometheus-node-exporter --web.listen-address=0.0.0.0:9100 >/var/log/node_exporter.log 2>&1 & sleep 2; curl -s -m 5 http://127.0.0.1:9100/metrics | head -1' 2>&1)
  if echo "$out" | grep -q "^# HELP"; then
    emit "$name" '"status":"restarted"'
    return 0
  fi
  # 4) 本机 SSH 不通：经跳板
  for jump in "${JUMPS[@]}"; do
    [ "$jump" = "root@$ip" ] && continue  # 不经自身跳
    out=$(ssh -o BatchMode=yes -o ConnectTimeout=8 "$jump" \
      "ssh -o BatchMode=yes -o ConnectTimeout=8 $user@$ip 'nohup /usr/bin/prometheus-node-exporter --web.listen-address=0.0.0.0:9100 >/var/log/node_exporter.log 2>&1 & sleep 2; curl -s -m 5 http://127.0.0.1:9100/metrics | head -1'" 2>&1)
    if echo "$out" | grep -q "^# HELP"; then
      emit "$name" "\"status\":\"restarted_via_jump\",\"jump\":\"$jump\""
      chlog net-heal restart_via_jump "node_exporter 经跳板重启" "$name via $jump"
      return 0
    fi
  done
  emit "$name" '"status":"unreachable"'
  return 1
}

FAILED=()
for entry in "${NODES[@]}"; do
  IFS='|' read -r name ip user <<< "$entry"
  heal_node "$name" "$ip" "$user" || FAILED+=("$name")
done

# 汇总
RESULT="up=$((${#NODES[@]} - ${#FAILED[@]}))/down=${#FAILED[@]}"
emit "_summary" "\"status\":\"$RESULT\""

# 不可达节点发 P2 告警（若凭据在且失败非空）
# 先 resolve 上一轮的失败节点（本轮已恢复的）
if [ -f "$LAST_FAILED_FILE" ] && [ -f "$CRED_U_FILE" ] && [ -f "$CRED_P_FILE" ]; then
  LAST=$(cat "$LAST_FAILED_FILE" 2>/dev/null || echo "")
  if [ -n "$LAST" ]; then
    now=$(date -u +%Y-%m-%dT%H:%M:%SZ)
    USER_C=$(cat "$CRED_U_FILE"); PASS_C=$(cat "$CRED_P_FILE")
    AUTH=$(printf '%s:%s' "$USER_C" "$PASS_C" | base64)
    for node in $LAST; do
      # 只 resolve 本轮不再失败的
      still_failed=0
      for f in "${FAILED[@]}"; do [ "$f" = "$node" ] && still_failed=1; done
      if [ $still_failed -eq 0 ]; then
        payload=$(printf '[{"labels":{"alertname":"NetHealUnreachable","instance":"%s","severity":"warning","team":"observability"},"annotations":{"summary":"网络自愈: 节点已恢复: %s"},"startsAt":"%s","endsAt":"%s"}]' \
          "$node" "$node" "$now" "$now")
        curl -s -m 10 -X POST -H "Authorization: Basic $AUTH" -H "Content-Type: application/json" \
          -d "$payload" "$ALERT_URL" >/dev/null 2>&1 && \
          emit "_resolve" "\"status\":\"resolved\",\"node\":\"$node\""
      fi
    done
  fi
fi

if [ ${#FAILED[@]} -gt 0 ] && [ -f "$CRED_U_FILE" ] && [ -f "$CRED_P_FILE" ]; then
  now=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  end=$(date -u -v+30M +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -d "+30 minutes" +%Y-%m-%dT%H:%M:%SZ)
  USER_C=$(cat "$CRED_U_FILE"); PASS_C=$(cat "$CRED_P_FILE")
  AUTH=$(printf '%s:%s' "$USER_C" "$PASS_C" | base64)
  payload=$(printf '[{"labels":{"alertname":"NetHealUnreachable","instance":"%s","severity":"warning","team":"observability"},"annotations":{"summary":"网络自愈: 节点经全部路径不可达: %s"},"startsAt":"%s","endsAt":"%s"}]' \
    "${FAILED[*]}" "${FAILED[*]}" "$now" "$end")
  curl -s -m 10 -X POST -H "Authorization: Basic $AUTH" -H "Content-Type: application/json" \
    -d "$payload" "$ALERT_URL" >/dev/null 2>&1 && \
    emit "_alert" "\"status\":\"sent\",\"failed\":\"${FAILED[*]}\""
fi

# 记录本轮失败列表（供下轮 resolve）
printf '%s\n' "${FAILED[*]}" > "$LAST_FAILED_FILE" 2>/dev/null || true

exit 0
