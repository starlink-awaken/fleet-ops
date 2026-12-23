#!/usr/bin/env bash
# Install the tailscaled stale-state watchdog on a T0 node.
#
# Usage: sudo bash install-tailscaled-health-watchdog.sh [--host <hostname>]
#   --host 可选: 仅在指定主机名上生效(写入 service 的 Environment=).
#              不传 = 任意主机名都执行(默认, 便于批量部署到多台).
set -euo pipefail

[[ ${EUID:-$(id -u)} -eq 0 ]] || { echo "请用 sudo 运行: sudo bash $0" >&2; exit 2; }

PIN_HOST=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --host)
      [[ -n "${2:-}" ]] || { echo "--host 需要一个主机名" >&2; exit 2; }
      PIN_HOST="$2"
      shift 2
      ;;
    -h|--help)
      sed -n '2,6p' "$0"
      exit 0
      ;;
    *)
      echo "未知参数: $1" >&2
      exit 2
      ;;
  esac
done

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_SRC="$HERE/tailscaled-health-watchdog.sh"
SERVICE_SRC="$HERE/tailscaled-health-watchdog.service"
TIMER_SRC="$HERE/tailscaled-health-watchdog.timer"
BIN_DST=/usr/local/sbin/tailscaled-health-watchdog
SERVICE_DST=/etc/systemd/system/tailscaled-health-watchdog.service
TIMER_DST=/etc/systemd/system/tailscaled-health-watchdog.timer
STAMP=$(date -u +%Y%m%d-%H%M%S)

for src in "$BIN_SRC" "$SERVICE_SRC" "$TIMER_SRC"; do
  [[ -f "$src" ]] || { echo "缺少源文件: $src" >&2; exit 3; }
done

backup_if_present() {
  dst="$1"
  if [[ -e "$dst" ]]; then
    cp -p "$dst" "${dst}.bak-${STAMP}-tailscaled-watchdog"
    echo "backup=${dst}.bak-${STAMP}-tailscaled-watchdog"
  fi
}

install_atomic() {
  src="$1"
  dst="$2"
  mode="$3"
  tmp="${dst}.tmp-${STAMP}-$$"
  install -m "$mode" "$src" "$tmp"
  chown root:root "$tmp"
  mv -f "$tmp" "$dst"
  echo "installed=$dst"
}

backup_if_present "$BIN_DST"
backup_if_present "$SERVICE_DST"
backup_if_present "$TIMER_DST"
install_atomic "$BIN_SRC" "$BIN_DST" 0755
install_atomic "$SERVICE_SRC" "$SERVICE_DST" 0644
install_atomic "$TIMER_SRC" "$TIMER_DST" 0644

if [[ -n "$PIN_HOST" ]]; then
  dropin_dir=/etc/systemd/system/tailscaled-health-watchdog.service.d
  mkdir -p "$dropin_dir"
  dropin="$dropin_dir/10-pin-host.conf"
  printf '[Service]\nEnvironment=TAILSCALED_WATCHDOG_HOST=%s\n' "$PIN_HOST" >"$dropin"
  chmod 0644 "$dropin"
  echo "installed=$dropin (pin_host=$PIN_HOST)"
else
  dropin_dir=/etc/systemd/system/tailscaled-health-watchdog.service.d
  if [[ -f "$dropin_dir/10-pin-host.conf" ]]; then
    mv -f "$dropin_dir/10-pin-host.conf" "$dropin_dir/10-pin-host.conf.disabled-${STAMP}"
    echo "removed_pin_host_dropin=$dropin_dir/10-pin-host.conf.disabled-${STAMP}"
  fi
fi

systemctl daemon-reload
systemctl enable --now tailscaled-health-watchdog.timer >/dev/null
printf 'timer=%s\n' "$(systemctl is-active tailscaled-health-watchdog.timer)"
printf 'policy=threshold=3 cooldown=900s interval=60s\n'
