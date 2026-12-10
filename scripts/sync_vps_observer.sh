#!/usr/bin/env bash
# sync_vps_observer.sh —— 把仓库里的 hosts/vps-observer/ 部署到云端 VPS 的观察器目录,
#                        并核对现场是否漂移。
#
# 为什么要它: 云端 VPS 的固定观察器脚本(fleet-vps-probe-v1 / read-security)此前只活在
#              8 台机器的 /usr/local/libexec/work-agent-vps-observer/ 里, 仓库里没有副本。
#              ⇒ 改一次口径要在 8 台机器上手改, 且没有任何记录能证明"改了什么、改全了没"。
#              这份脚本把"仓 = 真源, 机上是部署产物"变成可执行的事实。
#
# 用法:
#   scripts/sync_vps_observer.sh --check            # 只比对漂移, 不写任何东西(退出码 1 = 有漂移)
#   scripts/sync_vps_observer.sh --apply             # 部署 read-security(先备份, 装完当场自检)
#   scripts/sync_vps_observer.sh --apply --host bd-bj
#   scripts/sync_vps_observer.sh --apply --remote-root /tmp/fleet-op-test   # 演练用: 换远端目录
#
# 主机清单来自 inventory/hosts.toml(zone=cloud 且 role=vps), 不在本脚本里另抄一份。
# 部署只动 read-security; fleet-vps-probe-v1 是汇总脚本, 除非它本身漂移否则不覆盖。
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="$REPO_ROOT/hosts/vps-observer"
REMOTE_ROOT="/usr/local/libexec/work-agent-vps-observer"
MODE="check"
ONLY=""
REMOTE_ROOT="/usr/local/libexec/work-agent-vps-observer"
# python 必须能 import tomllib(3.11+)。中枢的 /usr/bin/python3 是 3.9 ⇒ 没有 tomllib,
# 直接用 command -v python3 会让脚本在中枢上解析不了清单。逐个候选实测, 不猜。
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
    --remote-root) REMOTE_ROOT="$2"; shift 2 ;;
    -h|--help) sed -n '2,19p' "$0"; exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

if [ ! -d "$SRC" ]; then
  echo "找不到仓库副本: $SRC" >&2; exit 2
fi
if [ ! -x "$PY" ]; then
  echo "找不到 python3(用于读 inventory/hosts.toml)" >&2; exit 2
fi

TS="$(date +%Y%m%d-%H%M%S)"

say()  { printf '%s\n' "$*"; }
hr()   { printf '%s\n' "------------------------------------------------------------"; }

# 主机清单 = inventory/hosts.toml 里 zone=cloud 且 role=vps 的条目(SSOT, 不另抄一份)。
read_hosts() {
  "$PY" - "$ONLY" <<'PYEOF'
import sys, tomllib
only = sys.argv[1]
with open("inventory/hosts.toml", "rb") as fh:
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

remote_sha() {  # 远端文件 sha256(不存在或连不上输出 "")
  ssh -n -o ConnectTimeout=12 -o BatchMode=yes "$2" \
    "sha256sum '$REMOTE_ROOT/$1' 2>/dev/null | cut -d' ' -f1" 2>/dev/null || true
}

hr
say "仓库副本: $SRC"
say "模式: $MODE    $( [ "$MODE" = check ] && echo '(只读, 不写任何东西)' || echo '(会写远端)')"
hr

drift=0
checked=0
unreachable=0
while IFS="$(printf '\t')" read -r id alias status; do
  [ -n "$id" ] || continue
  local_sha=$(sha256sum "$SRC/read-security" | cut -d' ' -f1)
  remote=$(remote_sha read-security "$alias")
  if [ -z "$remote" ]; then
    unreachable=$((unreachable + 1))
    if [ "$status" = active ]; then
      drift=$((drift + 1))
      say "  $id ($alias, $status): 不可达 —— 在役主机无法核对(算作待处理)"
    else
      say "  $id ($alias, $status): 不可达 —— 非在役, 跳过"
    fi
    continue
  fi
  checked=$((checked + 1))
  if [ "$remote" = "$local_sha" ]; then
    say "  $id ($alias, $status): 一致"
    continue
  fi
  drift=$((drift + 1))
  say "  $id ($alias, $status): 漂移 (远端 ${remote:0:12} ≠ 仓库 ${local_sha:0:12})"
  if [ "$MODE" = apply ]; then
    say "    → 部署并自检"
    ssh -n -o ConnectTimeout=12 -o BatchMode=yes "$alias" \
      "set -e; mkdir -p '$REMOTE_ROOT'; cp -p '$REMOTE_ROOT/read-security' '$REMOTE_ROOT/read-security.bak-$TS'; cat > '$REMOTE_ROOT/.read-security.new' <<'__EOF__'
$(cat "$SRC/read-security")
__EOF__
      chmod 0755 '$REMOTE_ROOT/.read-security.new'
      sh -n '$REMOTE_ROOT/.read-security.new'
      mv '$REMOTE_ROOT/.read-security.new' '$REMOTE_ROOT/read-security'
      chmod 0755 '$REMOTE_ROOT/read-security'
      out=\$(sh '$REMOTE_ROOT/read-security'); echo \"自检输出: \$out\"
      echo \"\$out\" | grep -Eq '^(pwauth=[01]|f2b=(up|down))' || { echo '自检失败: 输出不符合约定' >&2; exit 1; }" \
      || { say "    ✗ $id 部署失败(旧文件保留在 read-security.bak-$TS)" >&2; exit 1; }
    say "    ✓ $id 已部署(旧版备份在 read-security.bak-$TS)"
  fi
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
say "部署完成: $checked 台已核对, $unreachable 台不可达"
