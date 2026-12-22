#!/usr/bin/env bash
# check-wg-return-path.sh —— 只读诊断：WireGuard 站点↔云端隧道的【回程】是否可达
#
# 背景（2026-12-21 归案，见 docs/INCIDENT-2026-12-18-unit-site-network-outage.md 5.9 十三）：
#   站点侧 wg-tsproxy 长期「0 B received」⇒ 只发不收 ⇒ 依赖它的 SSH SOCKS 隧道
#   (ts-proxy-tunnel-wg-hk.service, 127.0.0.1:17893) 结构上无法建立。
#   已实测坐实的根因是【站点公网入站不可达】⇒ WireGuard 需要「云端→站点」的单向回程，
#   而站点公网入口不接受任何入站连接（三个出口 IP × 六个端口，从云端实测全闭）。
#
# 本脚本只读：不写远端文件、不改配置、不重启任何 unit、不动防火墙。
#   抓包用 timeout N tcpdump | awk 在远端就地汇总 ⇒ 不落任何远端临时文件。
#
# 退出码：
#   0 = OK           双向已建立（握手新鲜 + 站点侧有入向字节）
#   2 = 单通         云端收到站点发来的握手包，但站点侧 rx=0 ⇒ 回程不通
#   3 = 反向单通     云端只在发、收不到站点任何包 ⇒ 站点出站也不通（更早的故障）
#   4 = 无流量       两侧都没看到握手包
#   5 = 前置失败     SSH 不可达 / wg 接口不存在 / 远端无 tcpdump
set -uo pipefail

SITE_HOST="${FLEETOPS_WG_SITE_HOST:-exec-host-01}"
CLOUD_HOST="${FLEETOPS_WG_CLOUD_HOST:-hk-vm}"
SITE_IF="${FLEETOPS_WG_SITE_IF:-wg-tsproxy}"
CLOUD_IF="${FLEETOPS_WG_CLOUD_IF:-wg-tsproxy}"
SITE_PORT="${FLEETOPS_WG_SITE_PORT:-51996}"
CLOUD_PORT="${FLEETOPS_WG_CLOUD_PORT:-51820}"
DUR=40
SSH_RETRIES="${FLEETOPS_WG_SSH_RETRIES:-5}"
PROBE_INBOUND=1
PROBE_PORTS="22 80 443"

usage() {
  cat <<'EOF'
用法: tools/check-wg-return-path.sh [选项]
  --site HOST            站点侧主机（默认 exec-host-01）
  --cloud HOST           云端主机（默认 hk-vm）
  --site-port N          站点侧 WireGuard 监听端口（默认 51996）
  --cloud-port N         云端侧 WireGuard 监听端口（默认 51820）
  --duration-sec N       同步抓包时长（默认 40）
  --ssh-retries N        SSH 读取重试次数（默认 5；家侧→站点链路实测间歇 banner 超时）
  --no-probe-inbound     跳过「从云端探测站点公网入站」补充取证
  -h, --help             本帮助
退出码: 0=双向已建立 2=单通(回程不通) 3=反向单通 4=无流量 5=前置失败
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --site) SITE_HOST="$2"; shift 2 ;;
    --cloud) CLOUD_HOST="$2"; shift 2 ;;
    --site-port) SITE_PORT="$2"; shift 2 ;;
    --cloud-port) CLOUD_PORT="$2"; shift 2 ;;
    --duration-sec) DUR="$2"; shift 2 ;;
    --ssh-retries) SSH_RETRIES="$2"; shift 2 ;;
    --no-probe-inbound) PROBE_INBOUND=0; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "未知参数: $1" >&2; usage >&2; exit 5 ;;
  esac
done

SSH_OPTS="-o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=10 -o ServerAliveCountMax=3"

die() { echo "前置失败: $*" >&2; exit 5; }

remote() {
  host="$1"; shift
  n=0
  while [ "$n" -lt "$SSH_RETRIES" ]; do
    n=$(( n + 1 ))
    out="$(ssh $SSH_OPTS "$host" "$@" 2>/dev/null)" && { printf '%s\n' "$out"; return 0; }
    sleep 3
  done
  return 1
}

# 抓包这类长命令不走 remote 的重试（timeout 的非零退出码不是"连不上"）
remote_capture() {
  host="$1"; shift
  ssh $SSH_OPTS "$host" "$@" 2>/dev/null
}

# 在远端就地统计 In/Out 包数、不同源地址个数、首个源地址（判断是否多 WAN 轮换）
SUMMARIZER='
{
  n = split($0, a, / +/); dir = ""; ipi = 0
  for (i = 1; i <= n; i++) {
    if (a[i] == "In") dir = "In"
    else if (a[i] == "Out") dir = "Out"
    else if (a[i] == "IP") ipi = i
  }
  if (dir == "In") { inb++; if (ipi) src[a[ipi+1]]++ }
  else if (dir == "Out") { outb++ }
}
END { d = 0; first = ""; for (k in src) { d++; if (first == "") first = k } printf "IN=%d OUT=%d SRC=%d SRC1=%s\n", inb+0, outb+0, d, first }
'

# 抓一次并汇总；SSH 偶发失败时重试一次（实测家侧→站点链路会间歇 banner 超时）
capture() {
  host="$1"; filter="$2"; out=""
  try=0
  while [ "$try" -lt 3 ]; do
    try=$(( try + 1 ))
    out="$(remote_capture "$host" "timeout $DUR tcpdump -nn -l -i any '$filter' 2>/dev/null | awk '$SUMMARIZER'" || true)"
    [ -n "$out" ] && break
    sleep 3
  done
  printf '%s\n' "$out"
}

field() { # field KEY  从 "K=V K=V ..." 里取 V
  echo "$1" | awk -v key="$2" '{for(i=1;i<=NF;i++) if (index($i, key "=") == 1) {print substr($i, length(key)+2); exit}}'
}

echo "=== 站点侧 $SITE_HOST ==="
SITE_DUMP="$(remote "$SITE_HOST" "wg show $SITE_IF dump" || true)"
[ -n "$SITE_DUMP" ] || die "站点侧读不到 wg show $SITE_IF dump（接口不存在 / 权限不足 / SSH 不可达）"
echo "$SITE_DUMP" | sed 's/^/  /'

echo "=== 云端侧 $CLOUD_HOST ==="
CLOUD_DUMP="$(remote "$CLOUD_HOST" "wg show $CLOUD_IF dump" || true)"
[ -n "$CLOUD_DUMP" ] || die "云端侧读不到 wg show $CLOUD_IF dump（接口不存在 / 权限不足 / SSH 不可达）"
echo "$CLOUD_DUMP" | sed 's/^/  /'

# wg dump 的 peer 行字段: pubkey psk endpoint allowedips latest_handshake rx tx keepalive
SITE_HS="$(echo "$SITE_DUMP" | awk 'NR>1 && $5 ~ /^[0-9]+$/ {print $5; exit}')"
SITE_RX="$(echo "$SITE_DUMP" | awk 'NR>1 && $6 ~ /^[0-9]+$/ {print $6; exit}')"
[ -n "$SITE_RX" ] || die "解析站点侧 wg dump 失败"
CLOUD_HS="$(echo "$CLOUD_DUMP" | awk 'NR>1 && $5 ~ /^[0-9]+$/ {print $5; exit}')"
CLOUD_RX="$(echo "$CLOUD_DUMP" | awk 'NR>1 && $6 ~ /^[0-9]+$/ {print $6; exit}')"
NOW="$(date +%s)"
if [ -n "$SITE_HS" ] && [ "$SITE_HS" -gt 0 ] 2>/dev/null; then SITE_AGE=$(( NOW - SITE_HS )); else SITE_AGE=-1; fi
if [ -n "$CLOUD_HS" ] && [ "$CLOUD_HS" -gt 0 ] 2>/dev/null; then CLOUD_AGE=$(( NOW - CLOUD_HS )); else CLOUD_AGE=-1; fi

echo
echo "=== 同步抓包 ${DUR}s（站点 udp ${SITE_PORT}/${CLOUD_PORT} ／ 云端 udp ${CLOUD_PORT}） ==="
SITE_TCPDUMP="$(remote "$SITE_HOST" "command -v tcpdump >/dev/null 2>&1 && echo HAVE_TCPDUMP || echo NO_TCPDUMP" || true)"
[ -n "$SITE_TCPDUMP" ] || die "站点侧 SSH 读数失败（连续 ${SSH_RETRIES} 次）⇒ 无法取证（这是家侧→站点链路问题，不是隧道问题）"
[ "$SITE_TCPDUMP" = "HAVE_TCPDUMP" ] || die "站点侧没有 tcpdump（无法抓包取证）"
CLOUD_TCPDUMP="$(remote "$CLOUD_HOST" "command -v tcpdump >/dev/null 2>&1 && echo HAVE_TCPDUMP || echo NO_TCPDUMP" || true)"
[ -n "$CLOUD_TCPDUMP" ] || die "云端侧 SSH 读数失败（连续 ${SSH_RETRIES} 次）"
[ "$CLOUD_TCPDUMP" = "HAVE_TCPDUMP" ] || die "云端侧没有 tcpdump（无法抓包取证）"

TMP_SITE="/tmp/.wg_site_cap.$$"
TMP_CLOUD="/tmp/.wg_cloud_cap.$$"
( capture "$SITE_HOST" "udp and (port $SITE_PORT or port $CLOUD_PORT)" > "$TMP_SITE" 2>&1 ) &
P1=$!
( capture "$CLOUD_HOST" "udp port $CLOUD_PORT" > "$TMP_CLOUD" 2>&1 ) &
P2=$!
wait $P1 $P2

SITE_CAP="$(cat "$TMP_SITE" 2>/dev/null)"
CLOUD_CAP="$(cat "$TMP_CLOUD" 2>/dev/null)"
rm -f "$TMP_SITE" "$TMP_CLOUD"

SITE_IN="$(field "$SITE_CAP" IN)"
SITE_OUT="$(field "$SITE_CAP" OUT)"
CLOUD_IN="$(field "$CLOUD_CAP" IN)"
CLOUD_OUT="$(field "$CLOUD_CAP" OUT)"
CLOUD_SRC="$(field "$CLOUD_CAP" SRC)"
SITE_IN="${SITE_IN:-0}"; SITE_OUT="${SITE_OUT:-0}"
CLOUD_IN="${CLOUD_IN:-0}"; CLOUD_OUT="${CLOUD_OUT:-0}"; CLOUD_SRC="${CLOUD_SRC:-0}"

echo "  站点侧抓包: IN=$SITE_IN OUT=$SITE_OUT"
echo "  云端侧抓包: IN=$CLOUD_IN OUT=$CLOUD_OUT  观测到的不同源地址数=$CLOUD_SRC"
echo "  站点 wg rx=$SITE_RX 字节, 握手年龄=${SITE_AGE}s; 云端 wg rx=$CLOUD_RX 字节, 握手年龄=${CLOUD_AGE}s"

# 补充取证：从云端这个【真实外部视角】探测站点公网 IP 的入站可达性
#   三态判读（openbsd nc 的三种输出，不可混同）：
#     "... open"              => 端口开着（包到达了目标机且端口在听）
#     "... Connection refused" => 目标回了 RST（包到达了边界，但该端口没在听）⇒ 入站路径本身是通的
#     "... Connection timed out"=> 静默丢弃（包连边界都没进）⇒ 运营商 CGNAT / 边界防火墙丢包
#   ⚠ 必须先过【自检】：用同一条 nc 探云端本机的公网 22 端口；自检不 open ⇒ 本次探测结果不可判。
PROBE_LINE="入站探测: 已跳过"
if [ "$PROBE_INBOUND" = "1" ]; then
  RAW_SRC="$(field "$CLOUD_CAP" SRC1)"
  SITE_SRC_IP="$(echo "$RAW_SRC" | tr -d ':' | cut -d. -f1-4 | head -1)"
  CLOUD_SELF_IP="$(remote "$CLOUD_HOST" "hostname -I" | awk '{print $1}')"
  if [ -n "$SITE_SRC_IP" ] && [ -n "$CLOUD_SELF_IP" ]; then
    PROBE_SCRIPT='probe(){ o=$(timeout 6 nc -z -v -w 5 "$1" "$2" 2>&1); case "$o" in *succeeded*|*" open") echo open;; *"Connection refused"*) echo refused;; *"Connection timed out"*) echo timeout;; *) echo unknown;; esac; }; echo "CONTROL $(probe "$2" 22)"; for p in $3; do echo "$p $(probe "$1" "$p")"; done'
    PROBE_OUT="$(remote "$CLOUD_HOST" "sh -c '$PROBE_SCRIPT' _ $SITE_SRC_IP $CLOUD_SELF_IP '$PROBE_PORTS'" || true)"
    echo "$PROBE_OUT" | sed "s/^/    探针: /"
    CONTROL="$(echo "$PROBE_OUT" | awk '$1=="CONTROL"{print $2}')"
    OPEN_N="$(echo "$PROBE_OUT" | awk '$1!="CONTROL" && $2=="open"' | wc -l | tr -d ' ')"
    REFUSED_N="$(echo "$PROBE_OUT" | awk '$1!="CONTROL" && $2=="refused"' | wc -l | tr -d ' ')"
    TIMEOUT_N="$(echo "$PROBE_OUT" | awk '$1!="CONTROL" && $2=="timeout"' | wc -l | tr -d ' ')"
    UNKNOWN_N="$(echo "$PROBE_OUT" | awk '$1!="CONTROL" && $2=="unknown"' | wc -l | tr -d ' ')"
    PROBE_LINE="入站探测($SITE_SRC_IP, 端口 $PROBE_PORTS): open=$OPEN_N refused=$REFUSED_N timeout=$TIMEOUT_N unknown=$UNKNOWN_N"
    if [ "$CONTROL" != "open" ]; then
      PROBE_LINE="$PROBE_LINE ⇒ ⚠ 自检未过（探云端本机 22 端口得 '$CONTROL'，非 open）⇒ 本次探测结果【不可判】"
    elif [ "$OPEN_N" -gt 0 ]; then
      PROBE_LINE="$PROBE_LINE ⇒ 至少一个入站端口可达 ⇒ 不像是整条入站被封"
    elif [ "$REFUSED_N" -gt 0 ]; then
      PROBE_LINE="$PROBE_LINE ⇒ 目标回了 RST ⇒ 入站路径本身是通的（只是这些端口没在听）"
    elif [ "$TIMEOUT_N" -gt 0 ]; then
      PROBE_LINE="$PROBE_LINE ⇒ 全部【静默丢弃】(无 RST) ⇒ 包连站点边界都没进 ⇒ 与『站点公网入口不接收入站』一致"
    else
      PROBE_LINE="$PROBE_LINE ⇒ 未取得可判结果"
    fi
  else
    PROBE_LINE="入站探测: 未解析出站点源 IP 或云端自身 IP（可能站点出站也不通）⇒ 不可判"
  fi
fi
echo "  $PROBE_LINE"

echo
echo "=== 判定 ==="
python3 -c '
import sys
site_rx = int(sys.argv[1]); site_age = int(sys.argv[2])
cloud_in = int(sys.argv[3]); cloud_src = int(sys.argv[4]); cloud_out = int(sys.argv[5])
if site_rx > 0 and site_age >= 0 and site_age <= 300:
    print("VERDICT=OK 双向已建立: 站点侧 rx=%d B, 握手 %d 秒前" % (site_rx, site_age))
    sys.exit(0)
if cloud_in > 0:
    print("VERDICT=SINGLE_DIRECTION 回程不通: 云端收到站点 %d 个包(源地址 %d 个), 但站点侧 rx=%d B"
          % (cloud_in, cloud_src, site_rx))
    if cloud_src > 1:
        print("  注意: 观测到多个不同源地址 => 站点在多 WAN 间轮换（源地址会漂移）")
    print("  含义: WireGuard 需要『云端→站点』回程; 站点公网入口若不接受入站, 该隧道结构上无法建链")
    sys.exit(2)
if cloud_out > 0:
    print("VERDICT=REVERSE_ONLY 云端只发不收: 出站 %d, 入站 0 => 站点出站也不通" % cloud_out)
    sys.exit(3)
print("VERDICT=NO_TRAFFIC 两侧都没看到握手包")
sys.exit(4)
' "$SITE_RX" "$SITE_AGE" "$CLOUD_IN" "$CLOUD_SRC" "$CLOUD_OUT"
RC=$?
exit $RC
