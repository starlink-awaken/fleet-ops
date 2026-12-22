#!/usr/bin/env bash
# Install the unit-net-01 tailscaled stale-state watchdog.
set -euo pipefail

[[ ${EUID:-$(id -u)} -eq 0 ]] || { echo "请用 sudo 运行: sudo bash $0" >&2; exit 2; }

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
systemctl daemon-reload
systemctl enable --now tailscaled-health-watchdog.timer >/dev/null
printf 'timer=%s\n' "$(systemctl is-active tailscaled-health-watchdog.timer)"
printf 'policy=threshold=3 cooldown=900s interval=60s\n'
