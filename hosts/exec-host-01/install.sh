#!/usr/bin/env bash
# install.sh —— 把 hosts/exec-host-01/systemd/ 下的 unit 与 drop-in 落到 exec-host-01 上。
#
# 幂等: 重复执行不会产生副作用差异 —— 目标文件内容与源一致时不备份也不改动; 只有内容
#       变化时才留一份 .bak-<时间戳> 备份, 便于回滚。
#
# 不可逆动作: 无。本脚本不禁用、不删除任何既有 unit, 只做「备份 + 落盘 + daemon-reload
#       + restart + 自检」。
#
# 副作用提示: restart 三条隧道各产生 1 次 root SSH 登录(共 3 次), 是一次性动作而不是
#       重启风暴 —— 2026-12-08 那次事故正是「每秒一次」的登录尝试打出来的。
#
# 用法:
#   sudo hosts/exec-host-01/install.sh            # 部署
#   sudo hosts/exec-host-01/install.sh --check    # 只读: 打印将要落盘的内容, 不写任何东西
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
SRC="$REPO_ROOT/hosts/exec-host-01/systemd"
DEST="/etc/systemd/system"
MODE="apply"

UNITS=(
  "ts-controlplane-proxy.service"
  "ts-proxy-tunnel-sv.service"
  "ts-proxy-tunnel-hk.service"
  "ts-proxy-tunnel-wg-hk.service"
)

DROPINS=(
  "ts-controlplane-proxy.service.d/10-direct-fallback.conf"
  "ts-proxy-tunnel-sv.service.d/10-backoff.conf"
  "ts-proxy-tunnel-hk.service.d/10-backoff.conf"
  "ts-proxy-tunnel-wg-hk.service.d/10-backoff.conf"
)

PROXY_SRC="$REPO_ROOT/tools/ts_controlplane_proxy.py"
PROXY_DEST="/usr/local/bin/ts_controlplane_proxy.py"

while [ $# -gt 0 ]; do
  case "$1" in
    --check) MODE="check"; shift ;;
    -h|--help) sed -n '2,19p' "$0"; exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

if [ ! -d "$SRC" ]; then
  echo "找不到源目录: $SRC" >&2
  exit 2
fi

if [ "$MODE" = "apply" ] && [ "$(id -u)" -ne 0 ]; then
  echo "落盘到 $DEST 需要 root, 请用 sudo 重新执行" >&2
  exit 2
fi

say() { printf '%s\n' "$*"; }
hr()  { printf '%s\n' "------------------------------------------------------------"; }

install_one() {
  local src="$1" dest="$2" mode="${3:-0644}" backup=""
  if [ ! -f "$src" ]; then
    say "  缺少源文件: $src" >&2
    return 1
  fi
  if [ -f "$dest" ] && cmp -s "$src" "$dest"; then
    say "  = 已是最新: $dest"
    return 0
  fi
  if [ "$MODE" = "check" ]; then
    say "  将落盘: $dest"
    return 0
  fi
  if [ -f "$dest" ]; then
    backup="${dest}.bak-$(date +%Y%m%d-%H%M%S)"
    cp -a "$dest" "$backup"
    say "  备份旧文件: $backup"
  fi
  mkdir -p "$(dirname "$dest")"
  install -m "$mode" "$src" "$dest"
  say "  已落盘: $dest"
}

hr
say "源目录:   $SRC"
say "目标目录: $DEST"
say "模式:     $MODE"
hr

for unit in "${UNITS[@]}"; do
  say "unit $unit"
  install_one "$SRC/$unit" "$DEST/$unit"
done

for dropin in "${DROPINS[@]}"; do
  say "drop-in $dropin"
  install_one "$SRC/dropins/$dropin" "$DEST/$dropin"
done

say "proxy script"
install_one "$PROXY_SRC" "$PROXY_DEST" 0755

if [ "$MODE" = "check" ]; then
  hr
  say "只读检查结束, 未写任何东西"
  exit 0
fi

systemctl daemon-reload
for unit in "${UNITS[@]}"; do
  if ! systemctl restart "$unit"; then
    say "  重启失败: $unit(其余步骤继续)" >&2
  fi
done

hr
say "sha256sum(源 vs 目标):"
for unit in "${UNITS[@]}"; do
  sha256sum "$SRC/$unit" "$DEST/$unit"
done
for dropin in "${DROPINS[@]}"; do
  sha256sum "$SRC/dropins/$dropin" "$DEST/$dropin"
done
sha256sum "$PROXY_SRC" "$PROXY_DEST"

hr
say "systemctl is-active:"
for unit in "${UNITS[@]}"; do
  printf '  %-34s %s\n' "$unit" "$(systemctl is-active "$unit" 2>/dev/null || echo unknown)"
done

hr
say "隧道退避生效值(期望 30):"
for unit in ts-proxy-tunnel-sv.service ts-proxy-tunnel-hk.service ts-proxy-tunnel-wg-hk.service; do
  printf '  %-34s RestartSec=%s\n' "$unit" "$(systemctl show "$unit" -p RestartSec --value 2>/dev/null || echo unknown)"
done

hr
say "代理实际生效的 ExecStart(期望: 不带禁用直连降级的那个参数):"
systemctl show ts-controlplane-proxy.service -p ExecStart --value 2>/dev/null | sed 's/^/  /' || true
hr
