#!/usr/bin/env bash
# 等一个 tailnet 节点重新上线, 上线后自动验收: tailscale ping + SSH。
#
# 用途: 单位站这类"集体脱网"事件里, 站点恢复后需要一条可重复的验收口径,
#       而不是人工一轮轮手敲 ping/ssh。
#
# 判据(2026-12-20 订正后定稿):
#   1) 存活判据 = ping 或 SSH 任一可达(不看单一通道)。
#      依据: 2026-12-20 02:33 复验窗口出现过 "SSH 通但 tailscale ping 超时"
#      (节点数据面已通、disco 层没回 pong); 只拿 ping 当唯一门禁会把已恢复
#      误判成未恢复, 守候器永远退不出 0。
#   2) 稳定判据 = --streak 指定的连续轮次全部通过。
#      依据: 单位站 2026-12-20 恢复后实测是"间歇可达"(40 轮里 ping 12/27、
#      SSH 10/27 成功), 单轮成功不能当恢复 ⇒ 默认 --streak 1, 抖动现场请用 3+。
#
# 纯只读: 只做 tailscale ping 与 ssh 探活, 不改任何远端状态、不写远端盘。
# 退出码: 0 = 已上线且验收通过 / 2 = 未上线或未达稳定标准 / 3 = 参数错误。
#
# 用法:
#   watch_tailnet_recovery.sh --peer 100.124.50.75 [--ssh-host unit-mac-02] \
#                             [--timeout-min 25] [--interval-sec 20] \
#                             [--streak 3] [--require either|both] [--state-file PATH]
set -uo pipefail

TS_BIN="${TS_BIN:-$(command -v tailscale || echo /usr/local/bin/tailscale)}"
PING_TIMEOUT="${PING_TIMEOUT:-5s}"
SSH_TIMEOUT="${SSH_TIMEOUT:-12}"
PEER=""
SSH_HOST=""
TIMEOUT_MIN=25
INTERVAL_SEC=20
STATE_FILE=""
REQUIRE="either"
STREAK=1

usage() {
  sed -n '2,24p' "$0" | sed 's/^# {0,1}//'
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --peer) PEER="${2:-}"; shift 2 ;;
    --ssh-host) SSH_HOST="${2:-}"; shift 2 ;;
    --timeout-min) TIMEOUT_MIN="${2:-}"; shift 2 ;;
    --interval-sec) INTERVAL_SEC="${2:-}"; shift 2 ;;
    --streak) STREAK="${2:-}"; shift 2 ;;
    --require) REQUIRE="${2:-}"; shift 2 ;;
    --state-file) STATE_FILE="${2:-}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "ERROR: 未知参数: $1" >&2; exit 3 ;;
  esac
done

if [[ -z "$PEER" ]]; then
  echo "ERROR: 必须给 --peer <tailnet-ip>" >&2
  exit 3
fi
if [[ ! -x "$TS_BIN" ]]; then
  echo "ERROR: 找不到 tailscale 客户端: $TS_BIN" >&2
  exit 3
fi
if [[ "$REQUIRE" != "either" && "$REQUIRE" != "both" ]]; then
  echo "ERROR: --require 只能是 either 或 both" >&2
  exit 3
fi
if ! [[ "$STREAK" =~ ^[0-9]+$ ]]; then
  echo "ERROR: --streak 必须是非负整数" >&2
  exit 3
fi

if [[ -z "$STATE_FILE" ]]; then
  STATE_FILE="/tmp/tailnet-recovery-$(printf '%s' "$PEER" | tr '.' '_').log"
fi

log() {
  printf '%s %s\n' "$(date -u +%FT%TZ)" "$*" >> "$STATE_FILE"
  printf '%s %s\n' "$(date -u +%FT%TZ)" "$*"
}

ping_peer() {
  "$TS_BIN" ping -c 1 --timeout="$PING_TIMEOUT" "$PEER" >> "$STATE_FILE" 2>&1
}

ssh_peer() {
  [[ -n "$SSH_HOST" ]] || return 2
  ssh -o ConnectTimeout="$SSH_TIMEOUT" -o BatchMode=yes "$SSH_HOST" 'echo SSH_OK' >> "$STATE_FILE" 2>&1
}

# 存活 = ping 通 或 SSH 通(任一即可); 双通道都不可达才算离线。
alive() {
  if ping_peer; then return 0; fi
  if [[ -n "$SSH_HOST" ]] && ssh_peer; then return 0; fi
  return 1
}

# 单轮判定: either = 任一通道通即算过; both = 两通道都得通。
round_pass() {
  local p=1 s=1
  ping_peer || p=0
  if [[ -n "$SSH_HOST" ]]; then ssh_peer || s=0; else s=0; fi
  if [[ "$REQUIRE" == "both" ]]; then
    [[ "$p" -eq 1 && ( -z "$SSH_HOST" || "$s" -eq 1 ) ]]
  else
    [[ "$p" -eq 1 || "$s" -eq 1 ]]
  fi
}

log "开始守候 peer=$PEER ssh_host=${SSH_HOST:-none} require=$REQUIRE streak=$STREAK timeout_min=$TIMEOUT_MIN interval_sec=$INTERVAL_SEC state=$STATE_FILE"

deadline=$(( $(date +%s) + TIMEOUT_MIN * 60 ))
round=0
while [[ $(date +%s) -lt $deadline ]]; do
  round=$(( round + 1 ))
  if alive; then
    log "✅ 节点已上线 (round $round)，开始验收"
    break
  fi
  log "t=${round} 仍未上线: $PEER"
  sleep "$INTERVAL_SEC"
done

if ! alive; then
  log "❌ 超时: $TIMEOUT_MIN 分钟内 $PEER 未恢复可达"
  exit 2
fi

# ---- 稳定轮次: 连续 STREAK 轮全部通过才算恢复 ----
if [[ "$STREAK" -gt 0 ]]; then
  log "--- 稳定性: 需连续 $STREAK 轮通过 ---"
  streak_ok=0
  streak_fail=0
  for i in $(seq 1 "$STREAK"); do
    if round_pass; then
      streak_ok=$(( streak_ok + 1 ))
      log "稳定轮次 $i/$STREAK: 通过 (连续=$streak_ok)"
    else
      streak_fail=$(( streak_fail + 1 ))
      streak_ok=0
      log "稳定轮次 $i/$STREAK: 未通过 (连续归零)"
    fi
    sleep "$INTERVAL_SEC"
  done
  if [[ "$streak_ok" -lt "$STREAK" ]]; then
    log "❌ 未达成连续稳定: 连续通过 $streak_ok/$STREAK (失败轮次=$streak_fail)"
    log "⚠️ 判定为间歇可达(抖动), 不判为已恢复"
    exit 2
  fi
  log "稳定性达标: 连续 $STREAK 轮通过"
fi

log "--- tailscale ping x3 ---"
ping_ok=0
for i in 1 2 3; do
  if ping_peer; then
    ping_ok=$(( ping_ok + 1 ))
  fi
done
log "tailscale ping 成功 $ping_ok/3"

ssh_ok=0
if [[ -n "$SSH_HOST" ]]; then
  log "--- SSH 验收: $SSH_HOST ---"
  for i in 1 2; do
    if ssh_peer; then
      ssh_ok=$(( ssh_ok + 1 ))
    fi
    sleep 2
  done
  log "SSH 成功 $ssh_ok/2"
fi

channel="none"
if [[ "$ping_ok" -gt 0 && "$ssh_ok" -gt 0 ]]; then
  channel="ping+ssh"
elif [[ "$ping_ok" -gt 0 ]]; then
  channel="ping"
elif [[ "$ssh_ok" -gt 0 ]]; then
  channel="ssh"
fi
log "验收结论: ping=$ping_ok/3 ssh=$ssh_ok/2 承载通道=$channel state_file=$STATE_FILE"

if [[ "$REQUIRE" == "both" ]]; then
  if [[ "$ping_ok" -eq 0 ]]; then
    log "❌ 验收未通过(--require both): tailscale ping 全部失败"
    exit 2
  fi
  if [[ -n "$SSH_HOST" && "$ssh_ok" -eq 0 ]]; then
    log "❌ 验收未通过(--require both): SSH 全部失败"
    exit 2
  fi
  exit 0
fi

# either: 任一通道可达即视为恢复(但必须至少有一通道)。
if [[ "$ping_ok" -eq 0 && "$ssh_ok" -eq 0 ]]; then
  log "❌ 验收未通过: ping 与 SSH 均不可达"
  exit 2
fi
if [[ -z "$SSH_HOST" && "$ping_ok" -eq 0 ]]; then
  log "❌ 验收未通过: 未配置 --ssh-host 且 tailscale ping 全部失败"
  exit 2
fi
if [[ -n "$SSH_HOST" && "$ping_ok" -eq 0 ]]; then
  log "⚠️ 仅 SSH 通道可达: tailscale ping 未回 pong (数据面已恢复, disco 层未确认)"
fi
exit 0
