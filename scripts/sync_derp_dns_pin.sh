#!/usr/bin/env bash
# sync_derp_dns_pin.sh —— 保证云端 VPS 能解析【自建 DERP 的主机名】(derp.fshwjw.top)。
#
# 为什么要它(根因, 2026-12-11 实测, 台账 §0.77):
#   阿里云 ECS 的内网 DNS 是 100.100.100.100 —— 它落在 100.64.0.0/10 里, 而 Tailscale
#   把整段 100.64.0.0/10 路由到 tailscale0(table 52)⇒ ⇒ 那台机器的**所有公网域名**都
#   解析不了(实测 aly/bj-aly: dig @223.5.5.5 与 dig @8.8.8.8 都正常, 但系统解析器
#   100.100.100.100 被 tailnet 路由吞掉 ⇒ 实际一个都用不上)。
#   ⇒ ⇒ tailscaled 连不上【中枢的 home DERP】(derp.fshwjw.top)⇒ ⇒ 中枢↔它的 TCP 数据面
#      缺**反向腿**(对端 home DERP 不可达)⇒ ⇒ SSH 探针超时 ⇒ ⇒ 采集面把它报成
#      「中继路径不可达 / 节点在线但数据面不通」。
#   ⇒ ⚠ 方向指纹: `tailscale ping` 只走**正向腿**(中枢→对端 home DERP), 所以
#     **ping 通但 TCP 不通** —— 这两件事同时出现, 就是这个根因的指纹(而不是 DERP 抖动)。
#
# 修法: 在远端 /etc/hosts 钉一行 "<DERP_IP> <DERP_HOSTNAME>"(先备份 + 幂等)。
#   为什么钉 IP 而不是修解析器: 解析器是被**路由**吞掉的(修它要动路由并做持久化),
#   而 tailscaled 只需要解析**这一个**主机名 ⇒ ⇒ 钉子够用、确定、可审计、可回滚。
#
# 真源: 主机名从 config/derp_map.toml 派生(只取"按域名解析"的 region)⇒ 不另抄名单;
#       IP 默认在**本机**用公网 DNS 解析一次(不写死在脚本里)⇒ DERP 换 IP 时钉子会漂移,
#       --check 会当场抓到(不会拿着过期 IP 一直以为修好了)。
#
# 用法:
#   scripts/sync_derp_dns_pin.sh --check              # 只查不写(退出码 1 = 有漂移)
#   scripts/sync_derp_dns_pin.sh --apply               # 给解析不了的机器装钉子 / 刷新过期钉子
#   scripts/sync_derp_dns_pin.sh --check --host aly    # 只看一台
#   scripts/sync_derp_dns_pin.sh --apply --ip derp.fshwjw.top=203.0.113.9   # 指定 IP(演练/测试)
#
# ⚠ 本脚本会写远端 /etc/hosts ⇒ ⇒ 写之前一定先备份; 钉子只影响**这一个主机名**的解析,
#   不改解析器、不改路由 ⇒ ⇒ 影响面 = 一行 hosts 记录。
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
MODE="check"
ONLY=""
IP_OVERRIDE=""

# python 必须能 import tomllib(3.11+)。中枢的 /usr/bin/python3 是 3.9 ⇒ 没有 tomllib,
# 直接用 command -v python3 会让脚本在中枢上解析不了配置。逐个候选实测, 不猜。
# (与 scripts/sync_vps_observer.sh 同一判据 —— 同仓兄弟实现当判据, 不另立标准)
PY=""
for cand in "$(command -v python3 || true)" /opt/homebrew/bin/python3.13 /usr/local/bin/python3.13; do
  [ -n "$cand" ] && [ -x "$cand" ] || continue
  if "$cand" -c "import tomllib" >/dev/null 2>&1; then PY="$cand"; break; fi
done

while [ $# -gt 0 ]; do
  case "$1" in
    --check) MODE="check"; shift ;;
    --apply) MODE="apply"; shift ;;
    --host)  ONLY="$2"; shift 2 ;;
    --ip)    IP_OVERRIDE="$2"; shift 2 ;;
    -h|--help) sed -n '2,37p' "$0"; exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

if [ "$MODE" = "apply" ]; then
  set -euo pipefail
fi

if [ ! -f "$REPO_ROOT/config/derp_map.toml" ]; then
  echo "找不到期望值文件: $REPO_ROOT/config/derp_map.toml" >&2
  exit 2
fi
if [ ! -f "$REPO_ROOT/inventory/hosts.toml" ]; then
  echo "找不到清单: $REPO_ROOT/inventory/hosts.toml" >&2
  exit 2
fi
if [ -z "$PY" ]; then
  echo "找不到 python3(需支持 tomllib, 用于读 derp_map.toml / hosts.toml)" >&2
  exit 2
fi

TS="$(date +%Y%m%d-%H%M%S)"

say()  { printf '%s\n' "$*"; }
hr()   { printf '%s\n' "------------------------------------------------------------"; }

# 需要钉的主机名 = derp_map.toml 里「按域名解析」的 region 的 hostname。
# (按 IP 钉住的 region —— cert_name = sha256-raw:* 且 hostname 本身就是 IP —— 不需要 DNS。)
read_derp_hostnames() {
  "$PY" - "$REPO_ROOT/config/derp_map.toml" <<'PYEOF'
import re
import sys
import tomllib

with open(sys.argv[1], "rb") as fh:
    data = tomllib.load(fh)
names = []
for row in data.get("region") or ():
    hostname = row.get("hostname")
    if not isinstance(hostname, str) or not hostname:
        continue
    if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", hostname):   # 裸 IP 当主机名 ⇒ 不需要 DNS
        continue
    if hostname not in names:
        names.append(hostname)
for name in names:
    print(name)
PYEOF
}

# 主机清单 = inventory/hosts.toml 里 zone=cloud 且 role=vps 的条目(SSOT, 不另抄一份)。
read_hosts() {
  "$PY" - "$REPO_ROOT/inventory/hosts.toml" "$ONLY" <<'PYEOF'
import sys
import tomllib

only = sys.argv[2]
with open(sys.argv[1], "rb") as fh:
    data = tomllib.load(fh)
for entry in data.get("host", []):
    if entry.get("zone") != "cloud" or entry.get("role") != "vps":
        continue
    if only and entry.get("id") != only:
        continue
    alias = entry.get("ssh_alias") or entry.get("id")
    print(f"{entry['id']}\t{alias}\t{entry.get('status', '')}")
PYEOF
}

# 远端执行(只取 stdout; 退出码 = ssh 的退出码 ⇒ 能区分「连不上」与「连上了但解析不了」)
remote_run() {  # $1=alias $2=远端命令
  ssh -n -o ConnectTimeout=12 -o BatchMode=yes "$1" "$2" 2>/dev/null
}

# 远端能否解析该主机名(可移植: getent → python3 → nslookup, 谁能用用谁)
resolve_cmd() {  # $1=hostname
  printf '%s' "getent hosts '$1' 2>/dev/null || python3 -c 'import socket,sys; print(socket.gethostbyname(sys.argv[1]))' '$1' 2>/dev/null || nslookup '$1' 2>/dev/null | sed -n 's/.*Address: *//p'"
}

# 远端现有钉子(打印 "<ip> <hostname>" 或空)
pin_cmd() {  # $1=hostname
  printf '%s' "awk -v h='$1' '\$2 == h {print \$1, \$2}' /etc/hosts 2>/dev/null | head -1"
}

# 在远端装/刷 hosts 钉子: 备份 → 精确替换该主机名的那一行 → 幂等。
# ⚠ 不用 `ssh -n`: 远端脚本走 stdin 喂过去(-n 会关掉 stdin ⇒ 脚本根本送不到)。
# ⚠ 用 awk 精确比较 $2 == hostname(不用正则)⇒ ⇒ 主机名里的点号不会被当成通配符。
install_pin() {  # $1=alias $2=hostname $3=ip
  ssh -o ConnectTimeout=12 -o BatchMode=yes "$1" sh -s -- "$2" "$3" "$TS" >/dev/null 2>&1 <<'REMOTE'
set -e
name="$1"; ip="$2"; ts="$3"
cp -p /etc/hosts "/etc/hosts.bak-$ts"
awk -v h="$name" -v ip="$ip" '
  $2 == h { if (!done) { print ip, h; done=1 } ; next }
  { print }
' /etc/hosts > "/etc/hosts.new-$ts"
if ! grep -q -w "$name" "/etc/hosts.new-$ts"; then
  printf '%s %s\n' "$ip" "$name" >> "/etc/hosts.new-$ts"
fi
mv "/etc/hosts.new-$ts" /etc/hosts
getent hosts "$name"
REMOTE
}

# 本机解析该主机名 → IP(不经远端; 远端自己的解析器正是坏掉的东西)
resolve_locally() {  # $1=hostname
  if [ -n "$IP_OVERRIDE" ]; then
    local want="${IP_OVERRIDE%%=*}" ip="${IP_OVERRIDE#*=}"
    if [ "$want" = "$1" ]; then printf '%s\n' "$ip"; return 0; fi
    return 1
  fi
  "$PY" - "$1" <<'PYEOF'
import socket
import sys
print(socket.gethostbyname(sys.argv[1]))
PYEOF
}

hr
say "仓库: $REPO_ROOT"
say "模式: $MODE    $( [ "$MODE" = check ] && echo '(只读, 不写任何东西)' || echo '(会写远端 /etc/hosts)')"
hr

HOSTNAMES="$(read_derp_hostnames)"
if [ -z "$HOSTNAMES" ]; then
  echo "derp_map.toml 里没有「按域名解析」的 region ⇒ ⇒ 没有需要钉的主机名" >&2
  exit 2
fi
say "需要可达的主机名(派生自 config/derp_map.toml): $(echo "$HOSTNAMES" | tr '\n' ' ')"
hr

drift=0
checked=0
unreachable=0
while IFS="$(printf '\t')" read -r id alias status; do
  [ -n "$id" ] || continue
  for name in $HOSTNAMES; do
    resolved="$(remote_run "$alias" "$(resolve_cmd "$name")")"
    rc=$?
    if [ "$rc" -ne 0 ] && [ -z "$resolved" ]; then
      # 连不上 ⇒ 「读不到 ≠ 没有」⇒ ⇒ 判不了, 不算漂移(但要报出来)
      unreachable=$((unreachable + 1))
      say "  $id ($alias, $status): 不可达 ⇒ ⇒ 判不了 $name 是否可解析(不算漂移)"
      continue
    fi
    pin="$(remote_run "$alias" "$(pin_cmd "$name")")"
    pin_ip="$(echo "$pin" | awk '{print $1}')"
    if [ -z "$resolved" ] && [ -z "$pin" ]; then
      # 远端既解析不了、也没有钉子 ⇒ 这台机器的 TCP 数据面缺反向腿(§0.77 根因)
      drift=$((drift + 1))
      say "  $id ($alias, $status): 解析不了 $name ⇒ ⇒ 连不上中枢 home DERP ⇒ ⇒ 需装 hosts 钉子"
      if [ "$MODE" = apply ]; then
        ip="$(resolve_locally "$name" 2>/dev/null || true)"
        if [ -z "$ip" ]; then
          say "    ✗ 本机也解析不出 $name ⇒ ⇒ 不能凭猜装钉子 ⇒ 放弃(不写)" >&2
          exit 2
        fi
        say "    → 装钉子 $ip $name(备份 /etc/hosts.bak-$TS)"
        if ! install_pin "$alias" "$name" "$ip"; then
          say "    ✗ $id 装钉子失败(旧 hosts 保留在 /etc/hosts.bak-$TS)" >&2
          exit 1
        fi
        say "    ✓ $id 已装钉子(旧 hosts 备份在 /etc/hosts.bak-$TS)"
      fi
      continue
    fi
    checked=$((checked + 1))
    if [ -z "$pin" ]; then
      say "  $id ($alias, $status): 可解析 $name → $(echo "$resolved" | head -1)"
      continue
    fi
    # 有钉子 ⇒ 与当前公网 IP 比对 ⇒ DERP 换 IP 时钉子会过期(漂移)
    current_ip="$(resolve_locally "$name" 2>/dev/null || true)"
    if [ -z "$current_ip" ]; then
      say "  $id ($alias, $status): 已钉 $pin ⇒ 本机解析不出当前 IP ⇒ ⇒ 判不了钉子是否过期"
    elif [ "$current_ip" = "$pin_ip" ]; then
      say "  $id ($alias, $status): 已钉 $pin ⇒ 与当前公网 IP 一致 ⇒ OK"
    else
      drift=$((drift + 1))
      say "  $id ($alias, $status): 钉子过期 ⇒ 钉的是 $pin_ip, 当前公网 IP 是 $current_ip ⇒ ⇒ 需刷新"
      if [ "$MODE" = apply ]; then
        say "    → 刷新钉子 $current_ip $name(备份 /etc/hosts.bak-$TS)"
        if ! install_pin "$alias" "$name" "$current_ip"; then
          say "    ✗ $id 刷新钉子失败(旧 hosts 保留在 /etc/hosts.bak-$TS)" >&2
          exit 1
        fi
        say "    ✓ $id 钉子已刷新(旧 hosts 备份在 /etc/hosts.bak-$TS)"
      fi
    fi
  done
done < <(cd "$REPO_ROOT" && read_hosts)

hr
if [ "$MODE" = check ]; then
  if [ "$drift" -eq 0 ]; then
    say "漂移检查: $checked 台已核对, 0 处漂移, $unreachable 台不可达"
    exit 0
  fi
  say "漂移检查: $checked 台已核对, $drift 处需要处理, $unreachable 台不可达(--apply)"
  exit 1
fi
say "钉子同步完成: $checked 台已核对, $unreachable 台不可达"
