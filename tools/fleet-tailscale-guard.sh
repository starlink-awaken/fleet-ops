#!/bin/bash
# fleet-tailscale-guard.sh — 全网 tailscaled 守护（LAN 通道恢复 + 自动发现 + 防抖冷却）
#
# 设计要点：
#   1. 恢复通道必须走 LAN（直连或经跳板），绝不靠 tailnet 去重启一台 tailnet 已离线的机器；
#   2. 从 tailscale status --json 自动发现 peer，并从 inventory/hosts.toml 解析其 lan_ip 与 ssh_user；
#   3. 探活同时看进程与 BackendState / Self.Online（进程活着但控制面 offline 同样触发恢复）；
#   4. 支持 macOS launchctl 与 Linux systemctl 两种恢复，带进程启动宽限期与冷却窗口防抖动。
set -uo pipefail
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

REPO="${FLEET_OPS_REPO:-$HOME/Project/fleet-ops}"
LOG="${TS_GUARD_LOG:-$HOME/.local/state/fleet-ops/tailscale-guard.jsonl}"
STATE_DIR="${TS_GUARD_STATE_DIR:-$HOME/.local/state/fleet-ops/tailscale-guard}"
CHANGE_LOG="$REPO/tools/fleet-change-log.sh"
KEY="${TS_GUARD_SSH_KEY:-$HOME/.ssh/id_ed25519}"
JUMP="${TS_GUARD_JUMP:-xiamingxing@100.124.50.75}"
COOLDOWN_SEC="${TS_GUARD_COOLDOWN_SEC:-900}"
MIN_UPTIME_SEC="${TS_GUARD_MIN_UPTIME_SEC:-120}"
RUN_SELF="${TS_GUARD_RUN_SELF:-1}"
SELF_HOST=$(hostname -s 2>/dev/null || hostname)

DRY_RUN=0
ONLY_NAME=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --only) [ $# -ge 2 ] || { echo "--only requires a name" >&2; exit 2; }; ONLY_NAME="$2"; shift 2 ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

mkdir -p "$(dirname "$LOG")" "$STATE_DIR"
TMPD=$(mktemp -d "${TMPDIR:-/tmp}/ts-guard.XXXXXX") || exit 2
trap 'rm -rf "$TMPD"' EXIT

PY_BIN="${TS_GUARD_PY_BIN:-$(command -v python3 2>/dev/null || echo /usr/bin/python3)}"
SSH_BIN="${TS_GUARD_SSH_BIN:-$(command -v ssh 2>/dev/null || echo /usr/bin/ssh)}"
TS_BIN="${TS_GUARD_TS_BIN:-$(command -v tailscale 2>/dev/null || true)}"
if [ -z "$TS_BIN" ]; then
  for cand in /opt/homebrew/bin/tailscale /usr/local/bin/tailscale /Applications/Tailscale.app/Contents/MacOS/Tailscale; do
    if [ -x "$cand" ]; then TS_BIN="$cand"; break; fi
  done
fi

chlog() {
  [ "$DRY_RUN" -eq 1 ] && return 0
  [ -x "$CHANGE_LOG" ] && "$CHANGE_LOG" record "$@" >/dev/null 2>&1 || true
}
ts() { date -u +%Y-%m-%dT%H:%M:%SZ; }
emit() {
  local extra=""
  [ "$DRY_RUN" -eq 1 ] && extra=',"dry_run":true'
  echo "{\"ts\":\"$(ts)\",$2$extra}" >> "$LOG"
}

# 与既有 LaunchAgent 守护范围保持一致的排除前缀
EXCLUDE_PREFIXES=("derp-" "omlx-" "genesis-" "studio-" "vm-" "control-" "bot-" "infra-" "exec-" "unit-studio-" "unit-nas-" "mobile-mac-01")
is_excluded() {
  local name="$1" prefix
  for prefix in "${EXCLUDE_PREFIXES[@]}"; do
    [[ "$name" == "$prefix"* ]] && return 0
  done
  return 1
}

# 从 SSOT inventory/hosts.toml 提取 host 元数据（仅用标准库，兼容系统 python3.9）
if [ -f "$REPO/inventory/hosts.toml" ]; then
  "$PY_BIN" - "$REPO/inventory/hosts.toml" > "$TMPD/meta.tsv" <<'PY'
import os, re, sys
text = open(sys.argv[1], encoding="utf-8").read()
parts = re.split(r'(?m)^\[\[([A-Za-z0-9_]+)\]\]\s*$', text)
rows = []
ssh_dir = os.path.join(os.path.expanduser("~"), ".ssh")
for i in range(1, len(parts) - 1, 2):
    if parts[i] != "host":
        continue
    body = parts[i + 1]
    def val(k):
        m = re.search(r'(?m)^' + re.escape(k) + r'\s*=\s*"([^"]*)"', body)
        return m.group(1) if m else ""
    lan = val("lan_ip")
    tnet = val("tailnet_ip")
    user = val("ssh_user") or "xiamingxing"
    # 按节点 ssh_keys 声明挑本地存在的第一把私钥（如 X99 unit-node-03 仅接受 id_ed25519_um870）。
    km = re.search(r'(?m)^ssh_keys\s*=\s*\[([^\]]*)\]', body)
    ks = re.findall(r'"([^"]+)"', km.group(1)) if km else []
    kfile = ""
    for cand in ks:
        p = cand if "/" in cand else os.path.join(ssh_dir, cand)
        p = os.path.expanduser(p)
        if os.path.isfile(p):
            kfile = p
            break
    if not kfile and ks:
        c0 = ks[0]
        kfile = os.path.expanduser(c0 if "/" in c0 else os.path.join(ssh_dir, c0))
    for key in (val("id"), val("access_name"), val("tailnet_name")):
        if key:
            rows.append(f"{key}\t{lan}\t{tnet}\t{user}\t{kfile}")
sys.stdout.write("\n".join(rows) + ("\n" if rows else ""))
PY
else
  : > "$TMPD/meta.tsv"
fi

lookup_field() {
  local name="$1" col="$2"
  awk -F '\t' -v n="$name" -v c="$col" '$1 == n { if (c == 2) print $2; else if (c == 3) print $3; else if (c == 5) print $5; else print $4; exit }' "$TMPD/meta.tsv"
}

discover_nodes() {
  [ -z "$TS_BIN" ] && return 0
  "$TS_BIN" status --json 2>/dev/null | "$PY_BIN" -c '
import json, sys
try:
    d = json.load(sys.stdin)
except Exception:
    sys.exit(0)
for peer in (d.get("Peer") or {}).values():
    name = (peer.get("HostName") or "").strip()
    dns = (peer.get("DNSName") or "").rstrip(".")
    short_dns = dns.split(".")[0] if dns else ""
    # prefer inventory tailnet_name (DNS short) when available, else HostName
    print(short_dns or name)
' 2>/dev/null
}

ssh_exec() {
  local user="$1" ip="$2" jump="$3" script="$4" keyf="${5:-$KEY}"
  local opts=(-F /dev/null -o BatchMode=yes -o ConnectionAttempts=1 -o ConnectTimeout=4 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null)
  if [ -f "$keyf" ]; then
    opts+=(-o IdentitiesOnly=yes -i "$keyf")
  fi
  if [ -n "$jump" ]; then
    opts+=(-o "ProxyCommand=$SSH_BIN -F /dev/null -o BatchMode=yes -o ConnectTimeout=5 -o StrictHostKeyChecking=no -o ProxyCommand=none -W %h:%p $jump")
  fi
  "$SSH_BIN" "${opts[@]}" "$user@$ip" 'bash -s' <<< "$script"
}

PROBE_SCRIPT=$(cat <<'REMOTE_PROBE'
if ! pgrep -x tailscaled >/dev/null 2>&1; then
  echo "STATE:STOPPED:0"
  exit 0
fi
PID=$(pgrep -x tailscaled | head -n 1)
AGE=$(ps -o etimes= -p "$PID" 2>/dev/null | tr -d ' ')
if [ -z "$AGE" ] || printf '%s' "$AGE" | grep -q '[^0-9]'; then AGE=999; fi
TS=""
for t in tailscale /opt/homebrew/bin/tailscale /usr/local/bin/tailscale /Applications/Tailscale.app/Contents/MacOS/Tailscale; do
  if [ -x "$t" ]; then TS="$t"; break; fi
  if command -v "$t" >/dev/null 2>&1; then TS=$(command -v "$t"); break; fi
done
if [ -z "$TS" ]; then
  echo "STATE:RUNNING:$AGE"
  exit 0
fi
ST=$("$TS" status --self --json 2>/dev/null | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except Exception:
    print("UNKNOWN"); raise SystemExit
b = d.get("BackendState", "UNKNOWN")
# 2026-12-31 修：本机 tailscale status --self 的 Self.Online 是控制面 peer 视图字段，
# 在长轮询重连/网络切换时会单帧抖成 False 而 BackendState 仍为 Running；原先凭 online=False
# 判 OFFLINE 导致 unit-vm-02/unit-bot-05/unit-mac-02 等健康机每 ~20min 被误重启 tailscaled。
# 只要 BackendState=Running 即判 RUNNING；真正未连控制面会体现为 NoState/NeedsLogin/Stopped。
if b == "NeedsLogin":
    print("NEEDSLOGIN")
elif b == "Running":
    print("RUNNING")
else:
    print("OFFLINE:" + str(b))
' 2>/dev/null || echo UNKNOWN)
if [ "$ST" = "RUNNING" ]; then
  echo "STATE:RUNNING:$AGE"
elif [ "$ST" = "NEEDSLOGIN" ]; then
  echo "STATE:NEEDSLOGIN:$AGE"
elif printf '%s' "$ST" | grep -q '^OFFLINE:'; then
  echo "STATE:$ST:$AGE"
else
  echo "STATE:RUNNING:$AGE"
fi
REMOTE_PROBE
)

RECOVER_SCRIPT=$(cat <<'REMOTE_RECOVER'
if [ "$(uname -s)" = "Darwin" ]; then
  for label in com.tailscale.tailscaled sh.brew.tailscale; do
    plist="/Library/LaunchDaemons/$label.plist"
    [ -f "$plist" ] || continue
    if [ "$(id -u)" = "0" ]; then
      /bin/launchctl bootstrap system "$plist" 2>/dev/null
      sleep 1
      /bin/launchctl kickstart -k "system/$label" 2>/dev/null
    else
      sudo -n /bin/launchctl bootstrap system "$plist" 2>/dev/null
      sleep 1
      sudo -n /bin/launchctl kickstart -k "system/$label" 2>/dev/null
    fi
    sleep 6
    pgrep -x tailscaled >/dev/null 2>&1 && { echo RECOVERED; exit 0; }
  done
  echo FAILED
  exit 1
fi
if [ "$(id -u)" = "0" ]; then
  systemctl restart tailscaled 2>/dev/null
else
  sudo -n systemctl restart tailscaled 2>/dev/null
fi
sleep 8
pgrep -x tailscaled >/dev/null 2>&1 && { echo RECOVERED; exit 0; }
echo FAILED
exit 1
REMOTE_RECOVER
)

# 返回 0=up/跳过，1=已恢复或需恢复，2=异常/不可达
check_node() {
  local name="$1" tnet="$2" lan="$3" user="$4" keyf="${5:-$KEY}"
  local out="" state_line="" ch="" recover_ip="" recover_jump=""

  # 通道顺序：LAN 直连 → LAN 经跳板 → tailnet（tailnet 仅探测、不用于重启）
  if [ -n "$lan" ]; then
    out=$(ssh_exec "$user" "$lan" "" "$PROBE_SCRIPT" "$keyf" 2>/dev/null | tr -d '\000')
    state_line=$(printf '%s\n' "$out" | grep '^STATE:' | tail -n 1)
    if [ -n "$state_line" ]; then ch="lan"; recover_ip="$lan"; recover_jump=""; fi
  fi
  if [ -z "$state_line" ] && [ -n "$lan" ] && [ -n "$JUMP" ]; then
    out=$(ssh_exec "$user" "$lan" "$JUMP" "$PROBE_SCRIPT" "$keyf" 2>/dev/null | tr -d '\000')
    state_line=$(printf '%s\n' "$out" | grep '^STATE:' | tail -n 1)
    if [ -n "$state_line" ]; then ch="lan-jump"; recover_ip="$lan"; recover_jump="$JUMP"; fi
  fi
  if [ -z "$state_line" ] && [ -n "$tnet" ]; then
    out=$(ssh_exec "$user" "$tnet" "" "$PROBE_SCRIPT" "$keyf" 2>/dev/null | tr -d '\000')
    state_line=$(printf '%s\n' "$out" | grep '^STATE:' | tail -n 1)
    if [ -n "$state_line" ]; then ch="tailnet"; recover_ip=""; recover_jump=""; fi
  fi

  if [ -z "$state_line" ]; then
    if curl -s -m 5 -o /dev/null "http://$tnet:9100/metrics" 2>/dev/null; then
      emit "$name" "\"node\":\"$name\",\"status\":\"up\",\"note\":\"ssh-unreachable-node-up\""
      return 0
    fi
    emit "$name" "\"node\":\"$name\",\"status\":\"unreachable\""
    return 2
  fi

  local kind rest age
  kind="${state_line#STATE:}"; kind="${kind%%:*}"
  rest="${state_line##*:}"
  age="${rest:-0}"
  if [ -z "$age" ] || printf '%s' "$age" | grep -q '[^0-9]'; then age=0; fi

  if [ "$kind" = "RUNNING" ]; then
    emit "$name" "\"node\":\"$name\",\"status\":\"up\",\"channel\":\"$ch\""
    return 0
  fi
  if [ "$kind" = "NEEDSLOGIN" ]; then
    emit "$name" "\"node\":\"$name\",\"status\":\"needs-login\",\"channel\":\"$ch\""
    return 1
  fi

  # STOPPED 或 OFFLINE:* 需要恢复
  if [ -z "$recover_ip" ]; then
    emit "$name" "\"node\":\"$name\",\"status\":\"needs-lan-channel\",\"reason\":\"$kind\""
    return 1
  fi
  if [ "$kind" = "OFFLINE" ] && [ "$age" -lt "$MIN_UPTIME_SEC" ]; then
    emit "$name" "\"node\":\"$name\",\"status\":\"starting-grace\",\"age_s\":$age"
    return 0
  fi

  local cd_file="$STATE_DIR/cooldown-$name"
  if [ -f "$cd_file" ]; then
    local last now_ts
    last=$(stat -f %m "$cd_file" 2>/dev/null || stat -c %Y "$cd_file" 2>/dev/null || echo 0)
    now_ts=$(date +%s)
    if [ $((now_ts - last)) -lt "$COOLDOWN_SEC" ]; then
      emit "$name" "\"node\":\"$name\",\"status\":\"cooldown\",\"channel\":\"$ch\""
      return 1
    fi
  fi

  if [ "$DRY_RUN" -eq 1 ]; then
    emit "$name" "\"node\":\"$name\",\"status\":\"would_recover\",\"channel\":\"$ch\",\"state\":\"$kind\",\"ssh_user\":\"$user\""
    return 1
  fi

  # OFFLINE 二次确认（在宽限期与冷却门禁之后）：短隔再探一次，恢复 RUNNING 则视为单帧抖动不动 daemon。
  # 不额外 emit 中间记录，保持每轮每节点一条最终回执的契约。
  if [ "$kind" = "OFFLINE" ]; then
    sleep "${TS_GUARD_CONFIRM_DELAY:-4}"
    _out2=$(ssh_exec "$user" "$recover_ip" "$recover_jump" "$PROBE_SCRIPT" "$keyf" 2>/dev/null | tr -d '\000')
    _sl2=$(printf '%s\n' "$_out2" | grep '^STATE:' | tail -n 1)
    _k2="${_sl2#STATE:}"; _k2="${_k2%%:*}"
    if [ "$_k2" = "RUNNING" ]; then
      emit "$name" "\"node\":\"$name\",\"status\":\"up\",\"channel\":\"$ch\",\"note\":\"offline-flicker-confirmed\""
      return 0
    fi
  fi

  local r
  r=$(ssh_exec "$user" "$recover_ip" "$recover_jump" "$RECOVER_SCRIPT" "$keyf" 2>/dev/null)
  if printf '%s\n' "$r" | grep -q "RECOVERED"; then
    touch "$cd_file"
    emit "$name" "\"node\":\"$name\",\"status\":\"recovered\",\"channel\":\"$ch\",\"action\":\"restart-tailscaled\",\"state\":\"$kind\""
    chlog tailscale-guard recover "tailscaled 自动恢复" "$name via $ch ($kind)"
    return 1
  fi
  emit "$name" "\"node\":\"$name\",\"status\":\"failed\",\"channel\":\"$ch\""
  return 2
}

# ---- MBP 本机 ----
if [ "$RUN_SELF" = "1" ] && { [ -z "$ONLY_NAME" ] || [ "$ONLY_NAME" = "mbp" ]; }; then
  if pgrep -x tailscaled >/dev/null 2>&1; then
    emit "mbp" '"node":"mbp","status":"up","scope":"local"'
  elif [ "$DRY_RUN" -eq 1 ]; then
    emit "mbp" '"node":"mbp","status":"would_recover","scope":"local"'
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
fi

count=0
skipped_no_lan=0
if [ -n "$ONLY_NAME" ] && [ "$ONLY_NAME" != "mbp" ]; then
  peers="$ONLY_NAME"
else
  peers=$(discover_nodes)
fi

for name in $peers; do
  [ "$name" = "$SELF_HOST" ] 2>/dev/null && continue
  if [ -z "$ONLY_NAME" ] && is_excluded "$name"; then continue; fi
  if [ -n "$ONLY_NAME" ] && [ "$ONLY_NAME" != "mbp" ] && [ "$name" != "$ONLY_NAME" ]; then continue; fi
  tnet=$(lookup_field "$name" 3)
  lan=$(lookup_field "$name" 2)
  user=$(lookup_field "$name" 4)
  [ -z "$user" ] && user="xiamingxing"
  # 铁律1：恢复必须走 LAN。台账无 lan_ip 的节点（手机、个人设备、纯公网 VPS）无法走 LAN 恢复，
  # 原先对它们反复 SSH 超时再 curl 9100 失败，每小时刷 130+ 条 unreachable 并拖长整轮 3~4 分钟。
  if [ -z "$lan" ] && [ -z "$ONLY_NAME" ]; then
    skipped_no_lan=$((skipped_no_lan + 1))
    continue
  fi
  if [ -z "$tnet" ] && [ -n "$lan" ]; then tnet=""; fi
  keyf=$(lookup_field "$name" 5)
  [ -z "$keyf" ] && keyf="$KEY"
  check_node "$name" "$tnet" "$lan" "$user" "$keyf"
  count=$((count+1))
done

if [ "$count" -eq 0 ] && [ "$skipped_no_lan" -eq 0 ] && [ -z "$ONLY_NAME" ]; then
  echo "{\"ts\":\"$(ts)\",\"node\":\"_guard\",\"status\":\"discover_empty\",\"action\":\"skip_round\"}" >> "$LOG"
  echo "tailscale-guard: 发现为空（tailscale 无响应），跳过本轮"
  exit 0
fi

echo "tailscale-guard: $count 节点检查完成$([ "$DRY_RUN" -eq 1 ] && echo ' (dry-run)')"
exit 0
