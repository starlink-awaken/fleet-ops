#!/usr/bin/env bash
# T0 unit-node tailscaled health watchdog (2026-12-23: 从 unit-net-01 专用改为
# 任意节点通用; 2026-12-17 首次落地).
#
# This is a mitigation for a daemon that remains Running while its control-plane
# map becomes stale. It only restarts after consecutive stale observations and
# enforces a long restart cooldown so it cannot create a restart storm.
#
# TAILSCALED_WATCHDOG_HOST 留空 = 任意主机名都执行(默认, 便于批量部署);
# 显式设置时仅在该主机名上执行, 用于需要钉死单机的场景.
set -u -o pipefail

EXPECTED_HOST="${TAILSCALED_WATCHDOG_HOST:-}"
TS_BIN="${TAILSCALE_BIN:-/usr/bin/tailscale}"
TS_SOCKET="${TAILSCALE_SOCKET:-/var/run/tailscale/tailscaled.sock}"
SYSTEMCTL_BIN="${SYSTEMCTL_BIN:-/usr/bin/systemctl}"
PYTHON_BIN="${PYTHON_BIN:-/usr/bin/python3}"
TIMEOUT_BIN="${TIMEOUT_BIN:-/usr/bin/timeout}"
LOGGER_BIN="${LOGGER_BIN:-/usr/bin/logger}"
FLOCK_BIN="${FLOCK_BIN:-/usr/bin/flock}"
STATE_DIR="${TAILSCALED_WATCHDOG_STATE_DIR:-/run/tailscaled-health-watchdog}"
FAILURE_THRESHOLD="${TAILSCALED_WATCHDOG_FAILURE_THRESHOLD:-3}"
COOLDOWN_SEC="${TAILSCALED_WATCHDOG_COOLDOWN_SEC:-900}"
STATUS_TIMEOUT="${TAILSCALED_WATCHDOG_STATUS_TIMEOUT:-10}"
TAG="tailscaled-health-watchdog"

if [ "$(id -u)" -ne 0 ] && [ "${TAILSCALED_WATCHDOG_ALLOW_NONROOT:-0}" != "1" ]; then
  exit 2
fi

host=$(hostname -s 2>/dev/null || hostname 2>/dev/null || true)
if [ -n "$EXPECTED_HOST" ] && [ "$host" != "$EXPECTED_HOST" ]; then
  exit 0
fi
[ -x "$TS_BIN" ] || exit 0
[ -x "$SYSTEMCTL_BIN" ] || exit 0
[ -x "$PYTHON_BIN" ] || exit 0

mkdir -p "$STATE_DIR" 2>/dev/null || exit 0
chmod 0750 "$STATE_DIR" 2>/dev/null || true

LOCK_FILE="$STATE_DIR/lock"
exec 9>"$LOCK_FILE" || exit 0
if [ -x "$FLOCK_BIN" ]; then
  "$FLOCK_BIN" -n 9 || exit 0
fi

FAILURE_FILE="$STATE_DIR/consecutive-failures"
LAST_RESTART_FILE="$STATE_DIR/last-restart-epoch"

stamp() { date -u +%FT%TZ; }
log() {
  message="$*"
  if [ -x "$LOGGER_BIN" ]; then
    "$LOGGER_BIN" -t "$TAG" "$message" 2>/dev/null || true
  fi
  printf '%s %s\n' "$(stamp)" "$message"
}

read_int() {
  file="$1"
  value=0
  if [ -r "$file" ]; then
    value=$(awk 'NR == 1 && $1 ~ /^[0-9]+$/ { print $1; ok=1 } END { if (!ok) print 0 }' "$file" 2>/dev/null)
  fi
  printf '%s\n' "$value"
}

write_state() {
  file="$1"
  value="$2"
  tmp="${file}.tmp.$$"
  printf '%s\n' "$value" > "$tmp" || return 1
  chmod 0600 "$tmp" 2>/dev/null || true
  mv -f "$tmp" "$file"
}

status_json() {
  if [ -x "$TIMEOUT_BIN" ]; then
    "$TIMEOUT_BIN" "$STATUS_TIMEOUT" "$TS_BIN" --socket="$TS_SOCKET" status --json 2>/dev/null
  else
    "$TS_BIN" --socket="$TS_SOCKET" status --json 2>/dev/null
  fi
}

status_mode() {
  status_json | "$PYTHON_BIN" -c '
import json
import sys
try:
    data = json.load(sys.stdin)
    self_state = data.get("Self") or {}
    backend = data.get("BackendState")
    if backend != "Running":
        print("unavailable")
    elif self_state.get("Online") is True and self_state.get("InNetworkMap", True) is True and not data.get("Health", []):
        print("healthy")
    else:
        print("stale")
except Exception:
    print("unavailable")
'
}

mode=$(status_mode 2>/dev/null || printf 'unavailable')
case "$mode" in
  healthy)
    if [ -f "$FAILURE_FILE" ]; then
      log "recovered; clearing consecutive stale count"
      rm -f "$FAILURE_FILE"
    fi
    exit 0
    ;;
  unavailable)
    log "status unavailable; leaving systemd recovery in control"
    exit 0
    ;;
  stale)
    ;;
  *)
    log "unexpected status mode=$mode; leaving systemd recovery in control"
    exit 0
    ;;
esac

failures=$(( $(read_int "$FAILURE_FILE") + 1 ))
write_state "$FAILURE_FILE" "$failures" || exit 0
if [ "$failures" -lt "$FAILURE_THRESHOLD" ]; then
  log "stale tailscaled state; consecutive_failures=$failures/$FAILURE_THRESHOLD"
  exit 0
fi

now=$(date +%s)
last_restart=$(read_int "$LAST_RESTART_FILE")
if [ "$last_restart" -gt 0 ] && [ $((now - last_restart)) -lt "$COOLDOWN_SEC" ]; then
  log "stale state; restart cooldown active elapsed=$((now - last_restart))s/${COOLDOWN_SEC}s"
  exit 0
fi

if ! "$SYSTEMCTL_BIN" is-active --quiet tailscaled >/dev/null 2>&1; then
  log "stale state but tailscaled is not active; leaving systemd recovery in control"
  exit 0
fi

write_state "$LAST_RESTART_FILE" "$now" || exit 0
if "$SYSTEMCTL_BIN" restart tailscaled >/dev/null 2>&1; then
  rm -f "$FAILURE_FILE"
  log "restarted tailscaled after consecutive stale count=$failures"
else
  log "tailscaled restart command failed; systemd recovery remains in control"
fi
