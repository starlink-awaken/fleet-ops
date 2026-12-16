#!/usr/bin/env bash
# 运维中枢全网可达性验证脚本
#
# 用途: 在 Tailscale 控制台更新 ACL 后, 从多台节点实测中枢可达性。
# 每台被测节点都会:
#   1) 解析中枢 MagicDNS 名
#   2) 逐个探测中枢服务端口的 TCP 可达性
#   3) 发真实 HTTP 请求并记录状态码与耗时
#
# 用法:
#   tools/verify-ops-hub-reach.sh                 # 从本机验证
#   tools/verify-ops-hub-reach.sh unit-mac-01 unit-mac-04   # 经 ssh 到指定节点验证
#
# 环境覆盖:
#   HUB_HOST   中枢 MagicDNS 名 (默认 unit-mac-03.starling-lungfish.ts.net)

set -uo pipefail

HUB_HOST="${HUB_HOST:-unit-mac-03.starling-lungfish.ts.net}"
HUB_PORTS=(3000 18633)  # 跨洲 DERP 节点 RTT 可能 200ms+，超时统一放宽到 15s
HTTP_TARGETS=(
  "http://${HUB_HOST}:3000/?group=zone&range=48|HawkUI-Fleet 面板"
  "http://${HUB_HOST}:3000/api/overview|HawkUI-Fleet API"
  "http://${HUB_HOST}:18633/world.html|世界观察台页面"
  "http://${HUB_HOST}:18633/api/observatory/topology|世界观察台 API"
)

# 端口探测：优先 nc；无 nc 的精简系统（如 Alpine）降级用 bash /dev/tcp；
# 两者都不可用时返回 unknown（而不是谎报 CLOSED）。
port_open() {
  local host="$1" port="$2"
  if command -v nc >/dev/null 2>&1; then
    nc -z -w 15 "$host" "$port" >/dev/null 2>&1 && return 0 || return 1
  fi
  if command -v bash >/dev/null 2>&1; then
    timeout 15 bash -c "exec 3<>/dev/tcp/$host/$port" >/dev/null 2>&1 && return 0 || return 1
  fi
  return 2   # 无法判定
}

probe_local() {
  echo "== 探针节点: $(hostname 2>/dev/null || echo 本机) =="

  # DNS 解析: 优先直接用已知 tailnet IP, 避免解析阻塞。
  # HUB_IP 可由环境变量指定; 未指定时再走 DNS。
  local resolved="${HUB_IP:-}"
  if [[ -z "$resolved" ]]; then
    if command -v dscacheutil >/dev/null 2>&1; then
      resolved=$(dscacheutil -q host -a name "$HUB_HOST" 2>/dev/null | awk '/ip_address/{print $2; exit}')
    fi
  fi
  if [[ -z "$resolved" ]]; then
    resolved=$(python3 -c "import socket;print(socket.gethostbyname('$HUB_HOST'))" 2>/dev/null || true)
  fi
  if [[ -z "$resolved" ]]; then
    echo "  [FAIL] 无法解析 $HUB_HOST (可用 HUB_IP=... 直接指定)"
    return 1
  fi
  echo "  [ok] 中枢地址 $HUB_HOST -> $resolved"

  echo "-- TCP 端口可达性 --"
  local tcp_fail=0
  for p in "${HUB_PORTS[@]}"; do
    port_open "$resolved" "$p"
    case $? in
      0) echo "  [ok] :$p OPEN" ;;
      1) echo "  [FAIL] :$p CLOSED (可能被 Tailscale ACL 拒绝)"; tcp_fail=1 ;;
      *) echo "  [unknown] :$p 无 nc/bash 探测手段，以 HTTP 结果为准" ;;
    esac
  done

  # SSH 端口作为对照: 若 22 通而服务端口不通, 基本可判定为 ACL 按端口拒绝,
  # 而非网络/DNS/服务本身故障。
  port_open "$resolved" 22
  case $? in
    0) echo "  [info] :22 OPEN (对照) —— 若服务端口不通, 则为 ACL 按端口拒绝" ;;
    1) echo "  [info] :22 CLOSED (对照)" ;;
    *) echo "  [info] :22 无探测手段，跳过对照" ;;
  esac

  echo "-- HTTP 端到端 --"
  local http_fail=0
  for entry in "${HTTP_TARGETS[@]}"; do
    local url="${entry%%|*}" label="${entry##*|}"
    local out
    # 必须绕过本机代理: Clash 对 *.ts.net 域名会返回 502, 会掩盖真实可达性。
    # --connect-timeout 必需: 被 ACL 拒绝时连接会挂起而非立即失败。
    out=$(curl -s --noproxy '*' --connect-timeout 5 --max-time 12 -o /dev/null -w '%{http_code} %{time_total}' "$url" 2>/dev/null || echo "000 0")
    local code="${out%% *}"
    if [[ "$code" == "200" ]]; then
      echo "  [ok] $label -> HTTP $code (${out##* }s)"
    else
      echo "  [FAIL] $label -> HTTP $code"
      http_fail=1
    fi
  done

  if (( tcp_fail == 0 && http_fail == 0 )); then
    echo "  == 结论: 全通 =="
    return 0
  fi
  echo "  == 结论: 存在阻断 (若 TCP 也被拒, 需检查 Tailscale ACL 是否放行 tag:hub) =="
  return 1
}

if [[ $# -eq 0 ]]; then
  probe_local
  exit $?
fi

# 多节点模式: 把脚本复制到目标节点后本地执行(比 heredoc 喂给 ssh 稳定得多)。
SCRIPT_PATH="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")"
overall=0
for host in "$@"; do
  echo "########## $host ##########"
  if scp -q "$SCRIPT_PATH" "$host:/tmp/ops-hub-reach.sh" 2>/dev/null; then
    if ssh -o BatchMode=yes -o ConnectTimeout=10 "$host" 'timeout 60 bash /tmp/ops-hub-reach.sh' 2>&1 | sed 's/^/  /'; then
      echo "  => $host 全通"
    else
      echo "  => $host 存在阻断"
      overall=1
    fi
  else
    echo "  => 无法复制脚本到 $host (SSH 不通?)"
    overall=1
  fi
done

echo
if (( overall == 0 )); then
  echo "[PASS] 全部节点可达中枢"
else
  echo "[FAIL] 存在不可达节点"
fi
exit $overall
