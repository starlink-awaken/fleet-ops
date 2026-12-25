#!/usr/bin/env bash
# T0 unit-node tailscaled health watchdog (2026-12-23: 从 unit-net-01 专用改为
# 任意节点通用; 2026-12-17 首次落地; 2026-12-23 增加 launchd 后端覆盖 macOS).
#
# This is a mitigation for a daemon that remains Running while its control-plane
# map becomes stale. It only restarts after consecutive stale observations and
# enforces a long restart cooldown so it cannot create a restart storm.
#
# 后端(TAILSCALED_WATCHDOG_BACKEND, 默认自动探测):
#   systemd — Linux; 用 systemctl restart/is-active.
#   launchd — macOS; 用 launchctl kickstart -k / print 判断运行.
# 自动探测: 有 /usr/bin/systemctl 用 systemd, 否则有 /bin/launchctl 用 launchd.
#
# TAILSCALED_WATCHDOG_HOST 留空 = 任意主机名都执行(默认, 便于批量部署);
# 显式设置时仅在该主机名上执行, 用于需要钉死单机的场景.
set -u -o pipefail

EXPECTED_HOST="${TAILSCALED_WATCHDOG_HOST:-}"
SYSTEMCTL_BIN="${SYSTEMCTL_BIN:-/usr/bin/systemctl}"
LAUNCHCTL_BIN="${LAUNCHCTL_BIN:-/bin/launchctl}"
BACKEND="${TAILSCALED_WATCHDOG_BACKEND:-}"
if [ -z "$BACKEND" ]; then
  if [ -x "$SYSTEMCTL_BIN" ]; then
    BACKEND="systemd"
  elif [ -x "$LAUNCHCTL_BIN" ]; then
    BACKEND="launchd"
  else
    BACKEND="none"
  fi
fi
case "$BACKEND" in
  systemd)
    DEFAULT_TS_BIN="/usr/bin/tailscale"
    DEFAULT_TS_SOCKET="/var/run/tailscale/tailscaled.sock"
    DEFAULT_STATE_DIR="/run/tailscaled-health-watchdog"
    ;;
  launchd)
    DEFAULT_TS_BIN="/opt/homebrew/bin/tailscale"
    DEFAULT_TS_SOCKET="/var/run/tailscale.brew.sock"
    DEFAULT_STATE_DIR="/var/lib/tailscaled-health-watchdog"
    ;;
  *)
    DEFAULT_TS_BIN="/usr/bin/tailscale"
    DEFAULT_TS_SOCKET="/var/run/tailscale/tailscaled.sock"
    DEFAULT_STATE_DIR="/run/tailscaled-health-watchdog"
    ;;
esac
TS_BIN="${TAILSCALE_BIN:-$DEFAULT_TS_BIN}"
TS_SOCKET="${TAILSCALE_SOCKET:-$DEFAULT_TS_SOCKET}"
# launchd 下实际 label 可能是 com.tailscale.tailscaled(新版) 或 sh.brew.tailscale(旧版);
# 留空则自动挑一个 print 得到的.
LAUNCHD_LABEL="${TAILSCALED_WATCHDOG_LAUNCHD_LABEL:-}"
PYTHON_BIN="${PYTHON_BIN:-/usr/bin/python3}"
TIMEOUT_BIN="${TIMEOUT_BIN:-/usr/bin/timeout}"
LOGGER_BIN="${LOGGER_BIN:-/usr/bin/logger}"
FLOCK_BIN="${FLOCK_BIN:-/usr/bin/flock}"
STATE_DIR="${TAILSCALED_WATCHDOG_STATE_DIR:-$DEFAULT_STATE_DIR}"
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
[ -x "$PYTHON_BIN" ] || exit 0
if [ "$BACKEND" = "systemd" ] && [ ! -x "$SYSTEMCTL_BIN" ]; then
  exit 0
fi
if [ "$BACKEND" = "launchd" ] && [ ! -x "$LAUNCHCTL_BIN" ]; then
  exit 0
fi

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

# 解析 launchd label: 显式优先, 否则按新版/旧版顺序挑一个 print 得到的.
resolve_launchd_label() {
  if [ -n "$LAUNCHD_LABEL" ]; then
    printf '%s\n' "$LAUNCHD_LABEL"
    return 0
  fi
  for candidate in com.tailscale.tailscaled sh.brew.tailscale; do
    if "$LAUNCHCTL_BIN" print "system/$candidate" >/dev/null 2>&1; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  return 1
}

service_is_active() {
  if [ "$BACKEND" = "systemd" ]; then
    "$SYSTEMCTL_BIN" is-active --quiet tailscaled >/dev/null 2>&1
    return $?
  fi
  label="$(resolve_launchd_label)" || return 1
  "$LAUNCHCTL_BIN" print "system/$label" 2>/dev/null | grep -q 'state = running'
}

service_restart() {
  if [ "$BACKEND" = "systemd" ]; then
    "$SYSTEMCTL_BIN" restart tailscaled >/dev/null 2>&1
    return $?
  fi
  label="$(resolve_launchd_label)" || return 1
  # kickstart -k 会先停再起; 对 socket 激活的旧 job 也有效.
  "$LAUNCHCTL_BIN" kickstart -k "system/$label" >/dev/null 2>&1
}

mode=$(status_mode 2>/dev/null || printf 'unavailable')
case "$mode" in
  healthy)
    if [ -f "$FAILURE_FILE" ]; then
      log "recovered; clearing consecutive stale count"
      rm -f "$FAILURE_FILE"
    fi
    # 2026-12-23: 重启成功并恢复后必须清掉 last-restart, 否则冷却永远按"上一次重启"
    # 计时 —— 实测 infra-ops-01 重启后仅恢复约 4min 又 stale, 却被 900s 冷却压住
    # 11min 不能二次重启(可用率 ~27%)。冷却的语义是"防止重启无效时的风暴",
    # 重启既然恢复过, 下一次 stale 就该重新计数, 而不是继续等旧的冷却。
    if [ -f "$LAST_RESTART_FILE" ]; then
      log "recovered; clearing restart cooldown"
      rm -f "$LAST_RESTART_FILE"
    fi
    exit 0
    ;;
  unavailable)
    log "status unavailable; leaving service manager recovery in control"
    exit 0
    ;;
  stale)
    ;;
  *)
    log "unexpected status mode=$mode; leaving service manager recovery in control"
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

if ! service_is_active; then
  log "stale state but tailscaled is not active; leaving service manager recovery in control"
  exit 0
fi

write_state "$LAST_RESTART_FILE" "$now" || exit 0
if service_restart; then
  rm -f "$FAILURE_FILE"
  log "restarted tailscaled after consecutive stale count=$failures"
else
  log "tailscaled restart command failed; service manager recovery remains in control"
fi
