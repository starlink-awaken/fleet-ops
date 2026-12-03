#!/usr/bin/env bash
# L4 Tailscale controlplane proxy & SOCKS5 tunnel health watchdog.
# Checks each configured local SOCKS5 upstream against controlplane.tailscale.com;
# restarts a tunnel unit only after 2 consecutive probe failures (anti-flap),
# and ensures ts-controlplane-proxy.service stays active.
set -euo pipefail

STATE_DIR="/run/ts-proxy-watchdog"
mkdir -p "$STATE_DIR"

PROBE_URL="https://controlplane.tailscale.com/"
TIMEOUT_SEC=6
FAIL_THRESHOLD=2

log() {
  logger -t ts-proxy-watchdog "$*" || true
  printf '%s [ts-proxy-watchdog] %s\n' "$(date '+%F %T')" "$*"
}

# Ensure the HTTP CONNECT proxy itself is running
if ! systemctl is-active --quiet ts-controlplane-proxy.service; then
  log "ts-controlplane-proxy.service inactive; restarting"
  systemctl restart ts-controlplane-proxy.service || true
fi

# Format: "<port>:<systemd-unit>"
TARGETS=(
  "17893:ts-proxy-tunnel-wg-hk.service"
  "17891:ts-proxy-tunnel-sv.service"
  "17892:ts-proxy-tunnel-hk.service"
)

for entry in "${TARGETS[@]}"; do
  port="${entry%%:*}"
  unit="${entry#*:}"

  # Skip units that are not installed/enabled on this host
  if ! systemctl list-unit-files "$unit" --no-legend 2>/dev/null | grep -q "$unit"; then
    continue
  fi

  fail_file="$STATE_DIR/${unit}.fails"
  code="$(curl -sS --max-time "$TIMEOUT_SEC" --socks5-hostname "127.0.0.1:${port}" -o /dev/null -w '%{http_code}' "$PROBE_URL" 2>/dev/null || echo 000)"

  if [[ "$code" == "200" || "$code" == "301" || "$code" == "302" || "$code" == "307" || "$code" == "308" ]]; then
    if [[ -f "$fail_file" ]]; then
      rm -f "$fail_file"
      log "RECOVERED ${unit} (socks5:${port} HTTP ${code})"
    fi
  else
    prev=0
    if [[ -f "$fail_file" ]]; then
      prev="$(cat "$fail_file" 2>/dev/null || echo 0)"
    fi
    curr=$((prev + 1))
    printf '%s\n' "$curr" > "$fail_file"
    log "WARN ${unit} (socks5:${port} HTTP ${code}) consecutive_failures=${curr}/${FAIL_THRESHOLD}"
    if (( curr >= FAIL_THRESHOLD )); then
      log "HEAL restarting ${unit} after ${curr} consecutive failures"
      if [[ "$unit" == "ts-proxy-tunnel-wg-hk.service" ]]; then
        systemctl is-active --quiet wg-quick@wg-tsproxy.service || systemctl restart wg-quick@wg-tsproxy.service || true
      fi
      systemctl restart "$unit" || true
      rm -f "$fail_file"
    fi
  fi
done
