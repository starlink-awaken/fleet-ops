#!/usr/bin/env bash
# check-tailscale-underlay.sh —— 只读诊断：17893 的 **Tailscale 底座**与 site↔cloud-vps-02 连通性
#
# 背景（2026-12-21 底座迁移，见 docs/INCIDENT-2026-12-18-unit-site-network-outage.md §5.9 十四）：
#   17893（ts-proxy-tunnel-wg-hk.service）的底座已从 WireGuard 迁到 Tailscale：
#     SSH 目标 root@10.200.77.1（wg-tsproxy 地址） → root@100.102.71.17（cloud-vps-02 的 tailnet IP）。
#   前置条件是 tailnet ACL 放通 `tag:hv → 100.102.71.17:22` —— 因为 Tailscale 的
#   【节点可见性严格跟随 ACL】：没有放行关系，两端互相看不见，也就连不上。
#   ⚠ 旧底座的历史复检工具是 tools/check-wg-return-path.sh（留证用，本工具不替代它）。
#
# 本脚本只读：不写远端文件、不改配置、不动 ACL、不重启任何 unit、不改防火墙。
#   远端只跑只读查询命令；本地只做 JSON 解析；**不落任何本地临时文件**。
#
# 退出码：
#   0 = OK             17893 在听 + peer 可见 + TCP 22 通 + e2e 302 + 云端侧隧道会话在
#   2 = DEGRADED       底座可用但有降级（传输走 DERP 中继 / 可见性或 ACL 形态与预期不符 / 控制探针不过）
#   3 = FAILED         17893 未监听 / TCP 22 不通 / e2e 不通
#   4 = UNDETERMINED   前置缺失（远端无 tailscale / 无 curl / 本机无 python3 / 读数缺失）
#   5 = PRECONDITION   SSH 不可达（前置失败）
set -uo pipefail

SITE_HOST="${FLEETOPS_TS_SITE_HOST:-exec-host-01}"
CLOUD_HOST="${FLEETOPS_TS_CLOUD_HOST:-hk-vm}"
TS_IP="${FLEETOPS_TS_CLOUD_IP:-100.102.71.17}"
SITE_TS_IP="${FLEETOPS_TS_SITE_IP:-100.100.39.106}"
SOCKS_PORT="${FLEETOPS_TS_SOCKS_PORT:-17893}"
TUNNEL_UNIT="${FLEETOPS_TS_TUNNEL_UNIT:-ts-proxy-tunnel-wg-hk.service}"
SSH_RETRIES="${FLEETOPS_TS_SSH_RETRIES:-5}"
JUMP_HOST="${FLEETOPS_TS_JUMP_HOST:-}"
CHECK_ACL=0
ACL_API="${FLEETOPS_TS_ACL_API:-https://api.tailscale.com/api/v2/tailnet/-/acl}"
ACL_KEY_FILE="${FLEETOPS_TS_ACL_KEY_FILE:-$HOME/.config/fleet-ops/tskey}"

usage() {
  cat <<'EOF'
用法: tools/check-tailscale-underlay.sh [选项]
  --site HOST            站点侧主机（默认 exec-host-01；走 --jump 时请用 LAN 地址，因为
                         ~/.ssh/config 里 exec-host-01 自带 ProxyCommand，会盖掉 -J）
  --cloud HOST           云端主机（默认 hk-vm；用于交叉核对隧道会话是否真的建立）
  --cloud-ip IP          云端 tailnet IP（默认 100.102.71.17）
  --site-ip IP           站点自身 tailnet IP（默认 100.100.39.106；用作控制探针）
  --socks-port N         站点侧 SOCKS5 端口（默认 17893）
  --unit NAME            隧道 unit 名（默认 ts-proxy-tunnel-wg-hk.service）
  --jump HOST            走跳板连站点（家侧→站点 tailnet 链路实测间歇 banner 超时）
  --ssh-retries N        SSH 读取重试次数（默认 5）
  --check-acl            追加只读校验：live ACL 里是否含 tag:hv → <cloud-ip>:22 放行
  -h, --help             本帮助
退出码: 0=OK 2=DEGRADED 3=FAILED 4=UNDETERMINED 5=PRECONDITION
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --site) SITE_HOST="$2"; shift 2 ;;
    --cloud) CLOUD_HOST="$2"; shift 2 ;;
    --cloud-ip) TS_IP="$2"; shift 2 ;;
    --site-ip) SITE_TS_IP="$2"; shift 2 ;;
    --socks-port) SOCKS_PORT="$2"; shift 2 ;;
    --unit) TUNNEL_UNIT="$2"; shift 2 ;;
    --jump) JUMP_HOST="$2"; shift 2 ;;
    --ssh-retries) SSH_RETRIES="$2"; shift 2 ;;
    --check-acl) CHECK_ACL=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "未知参数: $1" >&2; usage >&2; exit 5 ;;
  esac
done

SSH_OPTS=(-o ConnectTimeout=15 -o BatchMode=yes -o ServerAliveInterval=10 -o ServerAliveCountMax=3)
if [ -n "$JUMP_HOST" ]; then SSH_OPTS+=(-J "$JUMP_HOST"); fi

# 只读地读一条远端命令。
# ssh 自身的失败码是 255；远端命令的非零退出码（例如 unit 不存在）不算「连不上」，不重试。
ssh_read() {
  local host="$1" cmd="$2" i=0 out="" rc=0
  while [ "$i" -lt "$SSH_RETRIES" ]; do
    i=$((i + 1))
    # shellcheck disable=SC2029  # 有意: 远端命令在本地拼成整串再交给远端 shell 执行
    out="$(ssh "${SSH_OPTS[@]}" "$host" "$cmd" 2>/dev/null)"
    rc=$?
    if [ "$rc" -ne 255 ]; then
      printf '%s' "$out"
      return 0
    fi
    sleep 3
  done
  printf '%s' "$out"
  return 1
}

emit() { printf '%s=%s\n' "$1" "$2"; }
degrade() { echo "VERDICT=DEGRADED $1"; exit 2; }

echo "# 17893 Tailscale 底座复检  $(date '+%Y-%m-%d %H:%M:%S %Z')"
emit "SITE" "$SITE_HOST"
emit "CLOUD" "$CLOUD_HOST"
emit "CLOUD_IP" "$TS_IP"
emit "SOCKS_PORT" "$SOCKS_PORT"

if ! command -v python3 >/dev/null 2>&1; then
  echo "VERDICT=UNDETERMINED 本机没有 python3（解析 tailscale/ACL JSON 需要）"
  exit 4
fi

# ---------- 1) 前置：站点侧 tailscale 是否可用（连不上 ⇒ 前置失败）----------
TS_BIN="$(ssh_read "$SITE_HOST" 'command -v tailscale || echo NONE')"
if [ "$TS_BIN" = "NONE" ] || [ -z "$TS_BIN" ]; then
  if ! ssh_read "$SITE_HOST" 'true' >/dev/null 2>&1; then
    echo "VERDICT=PRECONDITION 站点侧 SSH 不可达（连续 $SSH_RETRIES 次）"
    exit 5
  fi
  echo "VERDICT=UNDETERMINED 站点侧找不到 tailscale 命令"
  exit 4
fi
emit "TS_BIN" "$TS_BIN"

# ---------- 2) 17893 是否在监听（unit active 不算数 —— 那正是旧底座的假绿坑）----------
SS_OUT="$(ssh_read "$SITE_HOST" 'ss -ltn 2>/dev/null')"
LISTEN="$(printf '%s\n' "$SS_OUT" | awk -v p=":$SOCKS_PORT" '$4 ~ p"$" {n++} END {print n+0}')"
emit "SOCKS_LISTENING" "$LISTEN"

UNIT_STATE="$(ssh_read "$SITE_HOST" "systemctl is-active $TUNNEL_UNIT 2>/dev/null; true")"
emit "UNIT_STATE" "$UNIT_STATE"
UNIT_TARGET="$(ssh_read "$SITE_HOST" "systemctl show $TUNNEL_UNIT -p ExecStart --value 2>/dev/null; true")"
if [ -n "$UNIT_TARGET" ]; then
  case "$UNIT_TARGET" in
    *"$TS_IP"*) emit "UNIT_TARGET" "tailnet($TS_IP)"; UNIT_UNDERLAY="tailnet" ;;
    *10.200.77.*) emit "UNIT_TARGET" "wireguard(10.200.77.x)"; UNIT_UNDERLAY="wireguard" ;;
    *) emit "UNIT_TARGET" "unknown"; UNIT_UNDERLAY="unknown" ;;
  esac
else
  emit "UNIT_TARGET" "unknown"
  UNIT_UNDERLAY="unknown"
fi
emit "UNIT_UNDERLAY" "$UNIT_UNDERLAY"
UNIT_DEPS="$(ssh_read "$SITE_HOST" "systemctl show $TUNNEL_UNIT -p After -p Wants --value 2>/dev/null; true")"
emit "UNIT_DEPS_TAILSCALED" "$(case "$UNIT_DEPS" in *tailscaled.service*) echo yes ;; *) echo no ;; esac)"
emit "UNIT_DEPS_WGQUICK" "$(case "$UNIT_DEPS" in *wg-quick*) echo yes ;; *) echo no ;; esac)"

# ---------- 3) 节点可见性（= ACL 是否放通）：peer 在不在 netmap 里 ----------
# ⚠ tailscale 1.104.x 的 status --json 里 peer 的地址在 TailscaleIPs（旧版本叫 Addresses），
#   AllowedIPs 里是带 /32 的 CIDR —— 三个字段都判一遍，避免因版本差异误判「不可见」。
STATUS_JSON="$(ssh_read "$SITE_HOST" 'tailscale status --json 2>/dev/null')"
PEER_SEEN="$(printf '%s' "$STATUS_JSON" | python3 -c '
import json, sys
ip = sys.argv[1]
try:
    d = json.load(sys.stdin)
except Exception:
    print("unknown")
    sys.exit(0)
peers = d.get("Peer") or {}
hit = False
for p in peers.values():
    addrs = list(p.get("TailscaleIPs") or []) + list(p.get("Addresses") or [])
    addrs += [str(x).split("/")[0] for x in (p.get("AllowedIPs") or [])]
    if ip in addrs:
        hit = True
        break
print("yes" if hit else "no")
' "$TS_IP" 2>/dev/null)"
PEER_SEEN="${PEER_SEEN:-unknown}"
emit "PEER_VISIBLE" "$PEER_SEEN"

# ---------- 4) 传输路径（直连 or DERP 中继）----------
PING_LINE="$(ssh_read "$SITE_HOST" "timeout 20 tailscale ping --timeout=8s -c 1 $TS_IP 2>&1; true")"
emit "PING" "$(printf '%s' "$PING_LINE" | tr '\n' ' ')"
case "$PING_LINE" in
  *"via DERP"*) TRANS="derp" ;;
  *"pong from"*) TRANS="direct" ;;
  *) TRANS="none" ;;
esac
emit "TRANSPORT" "$TRANS"

# ---------- 5) site → cloud-vps-02 的 TCP 22 + 控制探针（探针自身是否可信）----------
TCP22="$(ssh_read "$SITE_HOST" "timeout 10 nc -z -w 6 $TS_IP 22 >/dev/null 2>&1 && echo open || echo closed; true")"
TCP22="${TCP22:-unknown}"
emit "TCP22" "$TCP22"
SELF_IP="$(ssh_read "$SITE_HOST" 'tailscale ip -4 2>/dev/null | head -1; true')"
emit "SITE_TS_IP_SEEN" "${SELF_IP:-unknown}"
# 读不到自身 tailnet IP 就退回配置值（否则探针目标会变成空）
SELF_IP="${SELF_IP:-$SITE_TS_IP}"
CONTROL="$(ssh_read "$SITE_HOST" "timeout 10 nc -z -w 6 $SELF_IP 22 >/dev/null 2>&1 && echo open || echo closed; true")"
CONTROL="${CONTROL:-unknown}"
emit "CONTROL_TCP22_SELF" "$CONTROL"

# ---------- 6) 经 17893 的 SOCKS5 e2e（这条底座的真实用途：出站到控制面/中继）----------
E2E="$(ssh_read "$SITE_HOST" "timeout 20 curl -sS -m 15 -o /dev/null -w '%{http_code}' --proxy socks5h://127.0.0.1:$SOCKS_PORT https://controlplane.tailscale.com/ 2>/dev/null; true")"
E2E="${E2E:-000}"
emit "E2E_HTTP" "$E2E"

# ---------- 7) 云端侧交叉核对：站点那条 SSH 隧道会话是否真的建立 ----------
#   站点发起的是 tailnet→公网的 TCP 22 会话（源地址 = 站点 tailnet IP），
#   在云端侧能看到 established，才说明底座不只是「端口在听」。
if ssh_read "$CLOUD_HOST" 'true' >/dev/null 2>&1; then
  CLOUD_SESS="$(ssh_read "$CLOUD_HOST" "ss -tn state established 2>/dev/null | grep -c '$SITE_TS_IP'; true")"
  CLOUD_SESS="${CLOUD_SESS:-0}"
  emit "CLOUD_TUNNEL_SESSIONS" "$CLOUD_SESS"
else
  # 云端读不到 ⇒ 不可判（不等于隧道没建链），不据此降级
  CLOUD_SESS="unknown"
  emit "CLOUD_TUNNEL_SESSIONS" "unknown(cloud-unreachable)"
fi

# ---------- 8) 可选：只读核对 live ACL 里的放行规则 ----------
ACL_RULE="skipped(not-requested)"
if [ "$CHECK_ACL" -eq 1 ]; then
  if [ -r "$ACL_KEY_FILE" ]; then
    KEY="$(cat "$ACL_KEY_FILE")"
    ACL_HIT="$(curl -sS -m 20 -H "Authorization: Bearer $KEY" "$ACL_API" 2>/dev/null | python3 -c '
import json, sys
ip = sys.argv[1]
try:
    d = json.load(sys.stdin)
except Exception:
    print("unknown")
    sys.exit(0)
grants = d.get("grants") or []
exact = [g for g in grants
         if g.get("src") == ["tag:hv"] and g.get("dst") == [ip] and g.get("ip") == ["tcp:22"]]
if exact:
    print("present")
else:
    loose = [g for g in grants
             if "tag:hv" in (g.get("src") or [])
             and any("tcp:22" in str(x) for x in (g.get("ip") or []))
             and (ip in (g.get("dst") or []) or "tag:worker" in (g.get("dst") or []))]
    print("present-variant" if loose else "absent")
' "$TS_IP" 2>/dev/null)"
    ACL_RULE="${ACL_HIT:-unknown}"
  else
    ACL_RULE="skipped(no-key-file)"
  fi
fi
emit "ACL_RULE" "$ACL_RULE"

# ---------- 判定 ----------
if [ "$LISTEN" = "0" ]; then
  echo "VERDICT=FAILED 17893 未监听（unit 报 $UNIT_STATE 也不作数 —— 这正是旧底座的假绿坑）"
  exit 3
fi
if [ "$UNIT_UNDERLAY" = "wireguard" ]; then
  echo "VERDICT=FAILED 隧道底座又退回 WireGuard（ExecStart 指向 10.200.77.x）⇒ 该链路实测不通"
  exit 3
fi
if [ "$UNIT_UNDERLAY" = "unknown" ]; then
  echo "VERDICT=FAILED 读不出隧道 unit 的 ExecStart 目标（读数缺失）"
  exit 4
fi
if [ "$TCP22" != "open" ]; then
  echo "VERDICT=FAILED site → $TS_IP:22 不通（$TCP22）"
  exit 3
fi
if [ "$E2E" != "302" ]; then
  echo "VERDICT=FAILED 经 $SOCKS_PORT 的 SOCKS5 e2e 异常（http=$E2E）"
  exit 3
fi
if [ "$PEER_SEEN" != "yes" ]; then
  degrade "底座可用但 netmap 里看不到 $TS_IP（可见性跟随 ACL）"
fi
if [ "$TRANS" != "direct" ]; then
  degrade "底座可用但传输路径是 $TRANS（非直连）"
fi
if [ "$CONTROL" != "open" ]; then
  degrade "控制探针未过（站点自身 tailnet IP 的 22 端口探测得 $CONTROL）⇒ 本次探测结果不完全可信"
fi
if [ "$CLOUD_SESS" = "0" ]; then
  degrade "云端侧看不到来自站点 tailnet IP 的 established 会话 ⇒ 隧道可能没真正建链"
fi
if [ "$ACL_RULE" = "absent" ]; then
  degrade "底座可用但 live ACL 里没有预期的放行规则（当前生效的可能是等价变体）"
fi

echo "VERDICT=OK 17893 在听 + $TS_IP 可见 + TCP 22 通 + e2e 302（传输 $TRANS，云端会话 $CLOUD_SESS 条）"
exit 0
