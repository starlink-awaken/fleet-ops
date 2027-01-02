#!/usr/bin/env bash
# fix-studio-01-thunderbolt-bridge-panic.sh — 关闭 studio-01 的 Thunderbolt Bridge 网络服务以切断 ACIO Dead-End 内核 panic 循环
#
# 背景（2026-12-31 C 级实测）：studio-01（unit-mac-01，Mac17,14 M5 Max）12 次内核 panic 均为
# LLC Bus error (SLVERR)，固定物理地址 0x2a9fd0010，位于 acio1（Thunderbolt 5 NHI）MMIO 窗口内偏移 +0xD0010。
# panic 前约 10 分钟起日志持续出现 AppleThunderboltIP "out of logout retries" 与 ACIO0/ACIO1 "Dead-End"
# 固件重启风暴（实测 40 分钟 ACIO FW READY 1764 次）。关闭 Thunderbolt Bridge 网络服务可终止 IP-over-Thunderbolt
# 会话与网桥流量，不影响 en0 有线 LAN（192.168.77.202）/ Wi-Fi / Tailscale。
#
# 安全保护：
#   - 若默认路由走 bridge0 则拒绝执行；
#   - 若桥网段 10.251.247.0/28 存在 ESTABLISHED TCP 连接则拒绝执行（除非显式 --force）；
#   - 变更前完整备份状态，关闭后 15s 验收失败自动回滚；不碰防火墙、不重启机器。
#
# 用法：
#   sudo bash fix-studio-01-thunderbolt-bridge-panic.sh
#   bash fix-studio-01-thunderbolt-bridge-panic.sh --dry-run
#   sudo bash fix-studio-01-thunderbolt-bridge-panic.sh --rollback <备份目录>
#   离线测试：--mock-dir <fixture目录> --backup-root <备份根目录> [--dry-run]
set -u -o pipefail

SERVICE="Thunderbolt Bridge"
IFACE="bridge0"
MOCK_DIR=""
BACKUP_ROOT="/var/backups"
DRY_RUN=0
FORCE=0
ROLLBACK_DIR=""

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --force) FORCE=1; shift ;;
    --mock-dir) MOCK_DIR="${2:-}"; shift 2 ;;
    --backup-root) BACKUP_ROOT="${2:-}"; shift 2 ;;
    --rollback) ROLLBACK_DIR="${2:-}"; shift 2 ;;
    -h|--help) sed -n '1,30p' "$0"; exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

normalize_enabled() {
  local v
  v=$(printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')
  case "$v" in
    enabled|on) echo "on" ;;
    *) echo "off" ;;
  esac
}

get_enabled() {
  local raw
  if [ -n "$MOCK_DIR" ]; then
    raw=$(cat "$MOCK_DIR/enabled" 2>/dev/null || echo "off")
  else
    raw=$(networksetup -getnetworkserviceenabled "$SERVICE" 2>/dev/null || true)
  fi
  normalize_enabled "$raw"
}

set_enabled() {
  local target="$1"
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "[dry-run] 设置 $SERVICE enabled = $target"
    return 0
  fi
  if [ -n "$MOCK_DIR" ]; then
    printf '%s\n' "$target" > "$MOCK_DIR/enabled"
  else
    networksetup -setnetworkserviceenabled "$SERVICE" "$target"
  fi
}

get_default_iface() {
  if [ -n "$MOCK_DIR" ]; then
    cat "$MOCK_DIR/default_iface" 2>/dev/null || echo "en0"
  else
    route -n get default 2>/dev/null | awk '/interface:/ {print $2; exit}'
  fi
}

bridge_is_up() {
  if [ -n "$MOCK_DIR" ]; then
    [ "$(cat "$MOCK_DIR/bridge_up" 2>/dev/null || echo 1)" = "1" ]
  else
    ifconfig "$IFACE" 2>/dev/null | awk 'NR==1 { f = ($0 ~ /<UP,/) } END { exit(f ? 0 : 1) }'
  fi
}

get_bridge_members() {
  if [ -n "$MOCK_DIR" ]; then
    return 0
  fi
  ifconfig "$IFACE" 2>/dev/null | awk '/^[[:space:]]*member:/ {print $2}'
}

bring_bridge_down() {
  local def_cur m
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "[dry-run] ifconfig ${IFACE} down（及非默认路由桥成员口 down）"
    return 0
  fi
  if [ -n "$MOCK_DIR" ]; then
    return 0
  fi
  def_cur=$(get_default_iface)
  networksetup -setv6off "$SERVICE" >/dev/null 2>&1 || true
  ifconfig "$IFACE" down 2>/dev/null || true
  for m in $(get_bridge_members); do
    if [ -n "$m" ] && [ "$m" != "$def_cur" ] && [ "$m" != "en0" ]; then
      ifconfig "$m" down 2>/dev/null || true
    fi
  done
}

bring_bridge_up() {
  local m
  if [ "$DRY_RUN" -eq 1 ] || [ -n "$MOCK_DIR" ]; then
    return 0
  fi
  networksetup -setv6automatic "$SERVICE" >/dev/null 2>&1 || true
  ifconfig "$IFACE" up 2>/dev/null || true
  for m in $(get_bridge_members); do
    if [ -n "$m" ]; then
      ifconfig "$m" up 2>/dev/null || true
    fi
  done
}

save_active_conns() {
  local out="$1"
  if [ -n "$MOCK_DIR" ]; then
    cat "$MOCK_DIR/active_conns.txt" > "$out" 2>/dev/null || : > "$out"
  else
    netstat -an -f inet 2>/dev/null | awk '$4 ~ /^10\.251\.247\./ || $5 ~ /^10\.251\.247\./ {print}' > "$out" || true
  fi
}

restore_from() {
  local bak="$1"
  [ -d "$bak" ] || { echo "备份目录不存在: $bak" >&2; exit 1; }
  local prev
  prev=$(cat "$bak/service-enabled.before" 2>/dev/null | tr -d '[:space:]')
  [ "$prev" = "on" ] || prev="off"
  echo "== 回滚 ${SERVICE} 至 enabled=${prev}（来源 ${bak}）=="
  set_enabled "$prev"
  if [ "$prev" = "on" ]; then
    bring_bridge_up
    if [ -z "$MOCK_DIR" ] && [ -f "$bak/bridge-members.txt" ]; then
      while IFS= read -r m; do
        [ -n "$m" ] && ifconfig "$m" up 2>/dev/null || true
      done < "$bak/bridge-members.txt"
    fi
  fi
  local i cur=""
  for i in 1 2 3 4 5 6 7 8 9 10; do
    cur=$(get_enabled)
    [ "$cur" = "$prev" ] && break
    sleep 1
  done
  if [ "$cur" != "$prev" ]; then
    echo "回滚校验失败：当前 enabled=${cur}，期望 $prev" >&2
    exit 1
  fi
  echo "回滚完成：enabled=$cur"
}

if [ -n "$ROLLBACK_DIR" ]; then
  if [ "$(id -u)" -ne 0 ] && [ -z "$MOCK_DIR" ]; then echo "回滚需 root 执行"; exit 2; fi
  restore_from "$ROLLBACK_DIR"
  exit 0
fi

if [ "$(id -u)" -ne 0 ] && [ -z "$MOCK_DIR" ] && [ "$DRY_RUN" -eq 0 ]; then
  echo "应用变更需 root 执行（只读预览请加 --dry-run）" >&2
  exit 2
fi

if [ -z "$MOCK_DIR" ] && ! command -v networksetup >/dev/null 2>&1; then
  echo "本工具仅支持 macOS（缺 networksetup）" >&2
  exit 1
fi

echo "== 1. 前置安全检查 =="
def_if=$(get_default_iface)
if [ "$def_if" = "$IFACE" ]; then
  echo "拒绝执行：默认路由走 ${IFACE}，关闭桥会影响本机网络连通性" >&2
  exit 1
fi
echo "默认路由接口: ${def_if:-未知}（非 bridge0，安全）"
cur_enabled=$(get_enabled)
echo "当前 $SERVICE enabled=$cur_enabled"

stamp=$(date -u +%Y%m%dT%H%M%SZ)
if [ "$DRY_RUN" -eq 1 ] && [ "$BACKUP_ROOT" = "/var/backups" ]; then
  bak=$(mktemp -d "${TMPDIR:-/tmp}/studio01-tb-dryrun.XXXXXX")
else
  bak="$BACKUP_ROOT/studio01-tb-bridge-$stamp"
  mkdir -p "$bak"
fi
printf '%s\n' "$cur_enabled" > "$bak/service-enabled.before"
if [ -z "$MOCK_DIR" ]; then
  networksetup -getinfo "$SERVICE" > "$bak/networksetup-getinfo.txt" 2>&1 || true
  ifconfig "$IFACE" > "$bak/ifconfig-bridge0.txt" 2>&1 || true
  get_bridge_members > "$bak/bridge-members.txt" 2>/dev/null || true
else
  cp "$MOCK_DIR/enabled" "$bak/enabled.fixture" 2>/dev/null || true
fi
save_active_conns "$bak/active-conns.txt"
estab=$(grep -c 'ESTABLISHED' "$bak/active-conns.txt" 2>/dev/null || true)
case "$estab" in ''|*[!0-9]*) estab=0 ;; esac
echo "桥网段 10.251.247.0/28 ESTABLISHED TCP 连接数: ${estab}（明细已存 $bak/active-conns.txt）"
if [ "$estab" -gt 0 ] && [ "$FORCE" -ne 1 ]; then
  echo "拒绝执行：桥网段存在 $estab 条已建立 TCP 连接，确认无业务依赖后可加 --force 重跑" >&2
  rm -rf "$bak"
  exit 1
fi

if [ "$cur_enabled" = "off" ]; then
  echo "$SERVICE 已是关闭状态，无需变更（无需回滚，空备份已清理）"
  rmdir "$bak" 2>/dev/null || true
  exit 0
fi

echo "== 2. 关闭 ${SERVICE} 服务 =="
set_enabled off
if [ "$DRY_RUN" -eq 0 ]; then
  # 非 dry-run 时同步 mock/真实 bridge_up 状态由系统自行体现；mock 下据此联动
  if [ -n "$MOCK_DIR" ] && [ "${MOCK_LINK_BRIDGE_UP:-1}" = "1" ]; then
    printf '0\n' > "$MOCK_DIR/bridge_up"
  elif [ -z "$MOCK_DIR" ]; then
    sleep 1
    bring_bridge_down
  fi
else
  bring_bridge_down
fi

if [ "$DRY_RUN" -eq 1 ]; then
  echo "[dry-run] 模拟验收通过（未做任何真实变更）"
  rm -rf "$bak"
  echo "DRY-RUN OK — 加 sudo 去掉 --dry-run 后正式执行"
  exit 0
fi

echo "== 3. 验收（最长 15 秒）=="
ok=0
for _ in $(seq 1 15); do
  cur=$(get_enabled)
  if [ "$cur" = "off" ] && ! bridge_is_up; then
    ok=1
    break
  fi
  if [ "$cur" = "off" ] && bridge_is_up; then
    bring_bridge_down
  fi
  sleep 1
done

if [ "$ok" -ne 1 ]; then
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "[dry-run] 模拟验收（非真实变更，不执行回滚）"
    rm -rf "$bak"
    exit 0
  fi
  echo "验收失败，自动回滚..." >&2
  DRY_RUN_SAVE=$DRY_RUN
  DRY_RUN=0
  restore_from "$bak"
  DRY_RUN=$DRY_RUN_SAVE
  exit 1
fi

echo "RESULT: PASS — $SERVICE 已关闭（enabled=$(get_enabled)）。"
echo "备份目录: $bak"
echo "回滚命令: sudo bash $0 --rollback $bak"
echo "后续观测（60 秒后跑，对比 Dead-End 是否归零）:"
echo "  /usr/bin/log show --last 2m --style compact --predicate 'eventMessage CONTAINS[c] \"Dead-End\"' | wc -l  # 须在 sh/bash 或用绝对路径 /usr/bin/log（zsh 内建 log 会报错）"
