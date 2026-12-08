#!/usr/bin/env bash
# L4 Tailscale controlplane proxy & SOCKS5 tunnel health watchdog.
# Checks each configured local SOCKS5 upstream against controlplane.tailscale.com;
# restarts a tunnel unit only after 2 consecutive probe failures (anti-flap),
# and ensures ts-controlplane-proxy.service stays active.
#
# 端到端代理探测 (PROXY_PROBE):
#   上游 SOCKS 与代理进程都"活着"时, 代理自身的请求处理链路仍可能 stall
#   (实测 2026-12-08 10:22-10:29: 代理进程未重启、进程存活, 但日志在 10:00:03 之后
#    完全静默直到 10:29:29, 期间 unit-mac-01..04 因控制面不可达同时掉出 tailnet)。
#   因此除逐条探测 SOCKS 上行外, 必须再经代理自身发一次真实请求, 才能发现"进程活着
#   但链路已死"这类故障; 连续失败达阈值即重启代理进程。
set -euo pipefail

STATE_DIR="/run/ts-proxy-watchdog"
mkdir -p "$STATE_DIR"

PROBE_URL="https://controlplane.tailscale.com/"
TIMEOUT_SEC=6
FAIL_THRESHOLD=2

# 代理自身的监听地址 (与 ts-controlplane-proxy.service 的 --bind 一致)
PROXY_PROBE_URL="http://127.0.0.1:17890"
PROXY_FAIL_FILE="${STATE_DIR}/ts-controlplane-proxy.service.fails"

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
  code="$(curl -sS --max-time "$TIMEOUT_SEC" --socks5-hostname "127.0.0.1:${port}" -o /dev/null -w '%{http_code}' "$PROBE_URL" 2>/dev/null)" || code=000
  [[ -n "$code" ]] || code=000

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

# ── 端到端代理探测 ────────────────────────────────────────────────────────
# 经代理自身发一次真实 CONNECT 请求(走 SOCKS 上行 ⇒ 控制面), 覆盖"进程活着但
# 请求处理链路 stall"的故障面。上面的逐条 SOCKS 探测无法发现这一类。
proxy_code="$(curl -sS --max-time "${TIMEOUT_SEC}" \
  --proxy "${PROXY_PROBE_URL}" \
  -o /dev/null -w '%{http_code}' \
  "${PROBE_URL}" 2>/dev/null)" || proxy_code=000
[[ -n "$proxy_code" ]] || proxy_code=000

if [[ "$proxy_code" == "200" || "$proxy_code" == "301" || "$proxy_code" == "302" \
   || "$proxy_code" == "307" || "$proxy_code" == "308" ]]; then
  if [[ -f "$PROXY_FAIL_FILE" ]]; then
    rm -f "$PROXY_FAIL_FILE"
    log "RECOVERED ts-controlplane-proxy.service (e2e HTTP ${proxy_code})"
  fi
else
  prev=0
  if [[ -f "$PROXY_FAIL_FILE" ]]; then
    prev="$(cat "$PROXY_FAIL_FILE" 2>/dev/null || echo 0)"
  fi
  curr=$((prev + 1))
  printf '%s\n' "$curr" > "$PROXY_FAIL_FILE"
  log "WARN ts-controlplane-proxy.service (e2e HTTP ${proxy_code}) consecutive_failures=${curr}/${FAIL_THRESHOLD}"
  if (( curr >= FAIL_THRESHOLD )); then
    log "HEAL restarting ts-controlplane-proxy.service after ${curr} consecutive e2e failures"
    systemctl restart ts-controlplane-proxy.service || true
    rm -f "$PROXY_FAIL_FILE"
  fi
fi
