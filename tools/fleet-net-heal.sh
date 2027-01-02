#!/bin/bash
# fleet-net-heal.sh — 网络自愈守护（自动发现版）
#
# 设计要点：
#   1. 从 tailslate status 自动发现所有在线节点（替代硬编码 NODES）
#   2. SSH 白名单：只有白名单内的 Linux 节点尝试免密重启 node_exporter
#   3. Mac/非白名单节点：只探测 9100，不尝试重启（无免密 SSH）
#   4. 三级探测：直接 9100 → SSH 进程检查 → 经跳板 SSH 重启
#   5. 边界：只重启 node_exporter 进程，不 reboot、不改防火墙
set -uo pipefail
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
DRY_RUN=0
[ "${1:-}" = "--dry-run" ] && DRY_RUN=1

LOG_DIR="${NET_HEAL_LOG_DIR:-$HOME/.local/state/fleet-ops}"
EVIDENCE="$LOG_DIR/net-heal.jsonl"
LAST_FAILED_FILE="$LOG_DIR/.net-heal-last-failed"
ALERTED_FILE="$LOG_DIR/.net-heal-alerted"
ALERT_URL="http://100.75.140.191:9093/api/v2/alerts"
CRED_U_FILE="$HOME/.config/genesis/prometheus-am.username"
CRED_P_FILE="$HOME/.config/genesis/prometheus-am.password"
JUMP="${NET_HEAL_JUMP:-xiamingxing@100.124.50.75}"
TS_BIN="${NET_HEAL_TS_BIN:-$(command -v tailscale 2>/dev/null || echo /opt/homebrew/bin/tailscale)}"
SSH_BIN="${NET_HEAL_SSH_BIN:-ssh}"
CURL_BIN="${NET_HEAL_CURL_BIN:-curl}"
FLEET_REPO="${FLEET_OPS_REPO:-$HOME/Project/fleet-ops}"
# 默认优先使用 Prometheus node-exporter-fleet 的目标清单作为守护范围（只含真正应跑 node_exporter 的节点）。
TARGETS_JSON="${NET_HEAL_TARGETS_JSON:-$HOME/monitoring/prometheus-fleet/file_sd/node-fleet.json}"

# SSH 免密白名单：只有这些 Linux 节点有免密 SSH，才尝试重启
SSH_WHITELIST=(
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

# 排除不需要守护的节点前缀（Mac/非 Linux/服务节点）
EXCLUDE_PREFIXES=("derp-" "omlx-" "genesis-" "studio-" "vm-" "control-" "unit-studio-" "unit-nas-" "mobile-mac-01" "mobile-phone-" "fleet-svc-" "unit-vm-" "mac-mini-" "mbp-")

mkdir -p "$LOG_DIR"
ts() { date -u +%Y-%m-%dT%H:%M:%SZ; }
emit() { local extra=""; [ "$DRY_RUN" -eq 1 ] && extra=",\"dry_run\":true"; echo "{\"ts\":\"$(ts)\",$2,\"node\":\"$1\"$extra}" >> "$EVIDENCE"; }

# 从 tailslate 自动发现在线节点
discover_nodes() {
  [ -x "$TS_BIN" ] || { command -v "$TS_BIN" >/dev/null 2>&1 || return 0; }
  "$TS_BIN" status --json 2>/dev/null | python3 -c "
import json, sys
try:
    d = json.load(sys.stdin)
    for peer in d.get('Peer', {}).values():
        dns = peer.get('DNSName', '').rstrip('.')
        name = dns.split('.')[0] if dns else ''
        ips = peer.get('TailscaleIPs', [])
        if name and ips:
            print(f'{name}|{ips[0]}')
except Exception:
    pass
" 2>/dev/null | sort -u
}

is_excluded() {
  local name="$1"
  for prefix in "${EXCLUDE_PREFIXES[@]}"; do
    [[ "$name" == "$prefix"* ]] && return 0
  done
  return 1
}

# 2026-12-31 修：原先只枚举全部 Tailscale Peer 探 9100（含手机、DERP、无 9100 暴露的云 VPS 等），
# 把 17 台非 node-exporter 目标长期判 down 并推送 NetHealUnreachable。有 node-fleet.json 时优先按它
# 圈定守护范围（同时用 Prometheus instance 标签名，与告警/仪表盘面一致）；无清单时回落原发现逻辑。
discover_targets() {
  if [ -f "$TARGETS_JSON" ]; then
    python3 - "$TARGETS_JSON" <<'PYEOF'
import json, sys
try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
    for grp in data:
        inst = (grp.get("labels") or {}).get("instance") or ""
        for t in grp.get("targets") or []:
            ip = t.split(":")[0]
            name = inst or ip
            if name and ip:
                print(f"{name}|{ip}")
                break
except Exception:
    pass
PYEOF
  else
    # EXCLUDE_PREFIXES 只用于未策展的 Tailscale 全量自动发现回落；node-fleet.json 本身是策展清单，
    # 不应把其中合法的 exporter 目标（如 control-01/unit-nas-01/studio-01/vm-*）再按前缀剔除。
    discover_nodes | while IFS='|' read -r _n _i; do
      [ -n "$_n" ] || continue
      if ! is_excluded "$_n"; then printf '%s|%s\n' "$_n" "$_i"; fi
    done
  fi
}

is_in_ssh_whitelist() {
  local name="$1"
  local short="${name#unit-}"
  for entry in "${SSH_WHITELIST[@]}"; do
    IFS='|' read -r wname wip wuser <<< "$entry"
    if [ "$wname" = "$name" ] || [ "$wname" = "$short" ]; then
      echo "$wip|$wuser"
      return 0
    fi
  done
  return 1
}

# 探测节点 9100
# 超时 10s 对齐 Prometheus scrape 默认超时：tailnet relay 高峰期单次 9100 请求可耗 3s+
# （2026-12-31 实测 studio-01 tailnet 请求 3.2s 偶发 >5s 超时，而 Prometheus 端 10s 抓取一直 up），
# 5s 过紧会把慢路径误判 unreachable。
probe_9100() {
  local ip="$1"
  "$CURL_BIN" -s -f --noproxy '*' -m 10 "http://$ip:9100/metrics" >/dev/null 2>&1
}

# 检查远端 node_exporter 进程是否在跑
check_process() {
  local ip="$1" user="$2" jump="$3"
  local opts=(-F /dev/null -n -o BatchMode=yes -o ConnectionAttempts=1 -o ConnectTimeout=6 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null)
  if [ -n "$jump" ]; then
    opts+=(-o "ProxyCommand=$SSH_BIN -F /dev/null -o BatchMode=yes -o ConnectTimeout=5 -o ProxyCommand=none -W %h:%p $jump")
  else
    opts+=(-o ProxyCommand=none)
  fi
  "$SSH_BIN" "${opts[@]}" "$user@$ip" \
    'pgrep -x node_exporter >/dev/null 2>&1 || pgrep -f /prometheus-node-exporter >/dev/null 2>&1 || pgrep -x prometheus-node >/dev/null 2>&1' 2>/dev/null
}

# 重启远端 node_exporter
restart_process() {
  local ip="$1" user="$2" jump="$3"
  local opts=(-F /dev/null -n -o BatchMode=yes -o ConnectionAttempts=1 -o ConnectTimeout=6 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null)
  if [ -n "$jump" ]; then
    opts+=(-o "ProxyCommand=$SSH_BIN -F /dev/null -o BatchMode=yes -o ConnectTimeout=5 -o ProxyCommand=none -W %h:%p $jump")
  else
    opts+=(-o ProxyCommand=none)
  fi
  local out
  out=$("$SSH_BIN" "${opts[@]}" "$user@$ip" \
    'nohup /usr/bin/prometheus-node-exporter --web.listen-address=0.0.0.0:9100 >/var/log/node_exporter.log 2>&1 & sleep 2; curl -s -m 5 http://127.0.0.1:9100/metrics | head -1' 2>&1)
  grep -q "^# HELP" <<< "$out"
}

heal_node() {
  local name="$1" ip="$2"

  # 1) 直接抓取探测
  if probe_9100 "$ip"; then
    emit "$name" '"status":"up"'
    return 0
  fi

  # 2) 检查是否在 SSH 白名单中
  local ssh_info
  ssh_info=$(is_in_ssh_whitelist "$name") || true
  if [ -z "$ssh_info" ]; then
    # 不在白名单：只记录不可达，不尝试重启
    emit "$name" '"status":"unreachable","reason":"no_ssh_whitelist"'
    return 1
  fi

  IFS='|' read -r wip wuser <<< "$ssh_info"

  # 3) 经 SSH 检查进程是否在跑（本机直连）
  local jump=""
  if [ "$wip" != "$ip" ]; then
    jump="$JUMP"
  fi
  if check_process "$wip" "$wuser" "$jump"; then
    # 进程在但 9100 不可达：网络路径抖动，不动作
    emit "$name" '"status":"waiting_network"'
    return 0
  fi

  # 4) 进程死：重启 node_exporter
  if [ "$DRY_RUN" -eq 1 ]; then
    emit "$name" '"status":"would_restart"'
    return 1
  fi
  if restart_process "$wip" "$wuser" "$jump"; then
    emit "$name" '"status":"restarted"'
    chlog net-heal restart "node_exporter 自动重启" "$name via $wip"
    return 0
  fi

  emit "$name" '"status":"failed"'
  return 1
}

# ---- 主逻辑 ----
# 加载 chlog 函数
CHANGE_LOG="$FLEET_REPO/tools/fleet-change-log.sh"
chlog() { [ "$DRY_RUN" -eq 1 ] && return 0; [ -x "$CHANGE_LOG" ] && "$CHANGE_LOG" record "$@" >/dev/null 2>&1 || true; }

FAILED=()
FAIL_COUNT=0
COUNT=0
while IFS='|' read -r name ip; do
  [ -z "$name" ] && continue
  COUNT=$((COUNT+1))
  if ! heal_node "$name" "$ip"; then FAILED+=("$name"); FAIL_COUNT=$((FAIL_COUNT+1)); fi
done < <(discover_targets)

# 防呆：发现为空 = tailscale status 无响应（DERP 抖动），不代表全网消失。
# 跳过本轮，不计 down、不发全网告警、不清上一轮失败记录。
if [ "$COUNT" -eq 0 ]; then
  emit "_guard" '"status":"discover_empty","action":"skip_round","note":"tailscale status 无响应，跳过本轮防误报"'
  echo "net-heal: 发现为空（tailscale 无响应），跳过本轮"
  exit 0
fi

# 汇总
RESULT="up=$((COUNT - FAIL_COUNT))/down=$FAIL_COUNT"
emit "_summary" "\"status\":\"$RESULT\",\"checked\":$COUNT"

# 处理告警：防抖（连续两轮失败或已在告警中才发/续发；单次探针瞬断不告警）
# 背景（2026-12-31 实测）：studio-01 单次 9100 探针瞬断（tailscale 正常、几分钟即恢复、Prometheus up=1）
# 旧逻辑一轮失败即发 NetHealUnreachable，制造告警噪声。真实故障最多延后一轮（~5 分钟）确认。
in_list() {
  local n="$1" l="$2" x
  for x in $l; do [ "$x" = "$n" ] && return 0; done
  return 1
}

LAST=$(cat "$LAST_FAILED_FILE" 2>/dev/null || echo "")
if [ -f "$ALERTED_FILE" ]; then
  ALERTED=$(cat "$ALERTED_FILE" 2>/dev/null || echo "")
else
  ALERTED="$LAST"
fi

# 本轮应告警集合：本轮失败 且（上轮也失败 或 已在告警中）
CONFIRM=()
for f in ${FAILED[@]+"${FAILED[@]}"}; do
  if in_list "$f" "$LAST" || in_list "$f" "$ALERTED"; then CONFIRM+=("$f"); fi
done

if [ "$DRY_RUN" -eq 0 ] && [ -f "$CRED_U_FILE" ] && [ -f "$CRED_P_FILE" ]; then
  now=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  USER_C=$(cat "$CRED_U_FILE"); PASS_C=$(cat "$CRED_P_FILE")
  AUTH=$(printf '%s:%s' "$USER_C" "$PASS_C" | base64)
  # 1) resolve：上轮已告警但本轮恢复的
  for node in $ALERTED; do
    still_failed=0
    for f in ${FAILED[@]+"${FAILED[@]}"}; do [ "$f" = "$node" ] && still_failed=1; done
    if [ $still_failed -eq 0 ]; then
      payload=$(printf '[{"labels":{"alertname":"NetHealUnreachable","instance":"%s","severity":"warning","team":"observability"},"annotations":{"summary":"网络自愈: 节点已恢复: %s"},"endsAt":"%s"}]' \
        "$node" "$node" "$now")
      if "$CURL_BIN" -s -f --noproxy '*' -m 10 -X POST -H "Authorization: Basic $AUTH" -H "Content-Type: application/json" \
        -d "$payload" "$ALERT_URL" >/dev/null 2>&1; then
        emit "_resolve" "\"status\":\"resolved\",\"target_node\":\"$node\""
      else
        emit "_resolve" "\"status\":\"resolve_failed\",\"target_node\":\"$node\""
      fi
    fi
  done
  # 2) alert：连续两轮失败或已在告警中的节点（每个独立 instance，省略 startsAt 保留首次触发时间）
  if [ "${#CONFIRM[@]}" -gt 0 ]; then
    end=$(date -u -v+30M +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -d "+30 minutes" +%Y-%m-%dT%H:%M:%SZ)
    payload=$(python3 - "$end" "${CONFIRM[@]}" <<'PYEOF'
import json, sys
end = sys.argv[1]
alerts = [{
    "labels": {"alertname": "NetHealUnreachable", "instance": n, "severity": "warning", "team": "observability"},
    "annotations": {"summary": f"网络自愈: node_exporter 不可达: {n}"},
    "endsAt": end,
} for n in sys.argv[2:] if n]
print(json.dumps(alerts, ensure_ascii=False))
PYEOF
)
    if "$CURL_BIN" -s -f --noproxy '*' -m 10 -X POST -H "Authorization: Basic $AUTH" -H "Content-Type: application/json" \
      -d "$payload" "$ALERT_URL" >/dev/null 2>&1; then
      emit "_alert" "\"status\":\"sent\",\"count\":${#CONFIRM[@]},\"failed\":\"${CONFIRM[*]}\""
    else
      emit "_alert" "\"status\":\"send_failed\",\"count\":${#CONFIRM[@]},\"failed\":\"${CONFIRM[*]}\""
      # 公网旁路（2027-01-02 手册候选②落地）：AM 不可达(内网断/AM 宕)时走
      # push_dual.sh 的 Bark 公网 APNs 通道，单位内网整体中断下告警不再全静默。
      # 仅在 push_dual.sh 存在且可执行时尝试；失败只回执不重试(下轮 net-heal 自带重试)。
      push_dual_bin="${NET_HEAL_PUSH_DUAL:-$(dirname "$0")/push_dual.sh}"
      if [ -x "$push_dual_bin" ]; then
        bypass_title="net-heal AM send_failed"
        bypass_body="AM 推送失败，node_exporter 不可达节点: ${CONFIRM[*]}"
        if "$push_dual_bin" "$bypass_title" "$bypass_body" >/dev/null 2>&1; then
          emit "_alert" "\"status\":\"bark_bypass_sent\",\"count\":${#CONFIRM[@]},\"failed\":\"${CONFIRM[*]}\""
        else
          emit "_alert" "\"status\":\"bark_bypass_failed\",\"count\":${#CONFIRM[@]},\"failed\":\"${CONFIRM[*]}\""
        fi
      fi
    fi
  fi
fi

if [ "$DRY_RUN" -eq 1 ]; then :
else
  if [ "$FAIL_COUNT" -gt 0 ]; then printf '%s\n' "${FAILED[*]}" > "$LAST_FAILED_FILE" 2>/dev/null || true; else : > "$LAST_FAILED_FILE"; fi
  printf '%s\n' "${CONFIRM[*]:-}" > "$ALERTED_FILE" 2>/dev/null || true
fi

echo "net-heal: $COUNT 节点检查完成，$FAIL_COUNT 个失败"
exit 0
