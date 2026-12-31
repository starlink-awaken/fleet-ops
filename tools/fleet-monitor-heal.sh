#!/bin/bash
# fleet-monitor-heal.sh — 监控栈自愈守护（Prometheus + Grafana）
#
# 设计要点：
#   1. 只通过 launchd 按原 plist 恢复（launchctl kickstart -k <label>），绝不硬编码二进制命令行
#      或裸 nohup 重启——Prometheus 带 --web.config.file，Grafana 经 grafana-with-prometheus-auth.sh
#      包装启动，绕过 launchd 会起错参数/缺认证并在原端口冲突（2026-12-31 实测根因）。
#   2. 进程不存在或 HTTP 不健康均先走 launchd 恢复，再做二次验证。
#   3. 回执每行是严格合法 JSON（{"ts","service","status"}，修复旧版多包一层 {} 的非法 JSON）；
#      任一服务最终未恢复则以非零退出码退出，绝不「failed 也 exit 0」假绿。
#   4. 边界：不改配置、不改防火墙、不 reboot；--dry-run 只探测记录不重启。
set -uo pipefail

LOG_DIR="${MONITOR_HEAL_LOG_DIR:-$HOME/.local/state/fleet-ops}"
LOG="$LOG_DIR/monitor-heal.jsonl"
mkdir -p "$LOG_DIR"

DRY_RUN=0
[ "${1:-}" = "--dry-run" ] && DRY_RUN=1

CHANGE_LOG="${MONITOR_HEAL_CHANGE_LOG:-$HOME/Project/fleet-ops/tools/fleet-change-log.sh}"
chlog() { [ "$DRY_RUN" -eq 1 ] && return 0; [ -x "$CHANGE_LOG" ] && "$CHANGE_LOG" record "$@" >/dev/null 2>&1 || true; }

LAUNCHCTL_BIN="${MONITOR_HEAL_LAUNCHCTL_BIN:-/bin/launchctl}"
PGREP_BIN="${MONITOR_HEAL_PGREP_BIN:-pgrep}"
CURL_BIN="${MONITOR_HEAL_CURL_BIN:-curl}"
SLEEP_SEC="${MONITOR_HEAL_SLEEP_SEC:-8}"

PROM_LABEL="${MONITOR_HEAL_PROM_LABEL:-com.worldgenesis.prometheus-fleet}"
GRAF_LABEL="${MONITOR_HEAL_GRAF_LABEL:-sh.brew.grafana}"
PROM_USER="${MONITOR_HEAL_PROM_USER:-admin}"
PROM_PW_FILE="${MONITOR_HEAL_PROM_PASSWORD_FILE:-$HOME/.config/genesis/prometheus-admin-password.txt}"

ts() { date -u +%Y-%m-%dT%H:%M:%SZ; }
emit() { echo "{\"ts\":\"$(ts)\",\"service\":\"$1\",\"status\":\"$2\"}" >> "$LOG"; }

# Prometheus 开启 --web.config.file basic auth 后 /-/healthy 无认证返回 401（实测 C），
# 必须携带认证探测，否则会把健康节点误判 401 并触发每 5min 重启循环。
# 认证通过 stdin 传给 curl --config -，密码不出现在命令行 argv / ps 输出里。
http_code_of() {
  local url="$1" auth_user="${2:-}" pw_file="${3:-}" code pw
  if [ -n "$auth_user" ] && [ -r "$pw_file" ]; then
    pw=$(tr -d '\r\n' < "$pw_file")
    code=$(printf 'user = "%s:%s"\n' "$auth_user" "$pw" | "$CURL_BIN" -s -m 5 -o /dev/null -w "%{http_code}" --config - "$url" 2>/dev/null || true)
  else
    code=$("$CURL_BIN" -s -m 5 -o /dev/null -w "%{http_code}" "$url" 2>/dev/null || true)
  fi
  [ -z "$code" ] && code="000"
  printf '%s' "$code"
}

# 按 launchd 标签通过原 plist 重启；未加载时若本用户 LaunchAgent plist 存在则 bootstrap。
kickstart_label() {
  local label="$1" uid target dom
  uid=$(id -u)
  for dom in "gui/$uid" system; do
    target="$dom/$label"
    if "$LAUNCHCTL_BIN" print "$target" >/dev/null 2>&1; then
      "$LAUNCHCTL_BIN" kickstart -k "$target" >/dev/null 2>&1
      return $?
    fi
  done
  local plist="$HOME/Library/LaunchAgents/$label.plist"
  if [ -f "$plist" ]; then
    "$LAUNCHCTL_BIN" bootstrap "gui/$uid" "$plist" >/dev/null 2>&1
    return $?
  fi
  return 1
}

heal_process() {
  local name="$1" pattern="$2" health_url="$3" label="$4" auth_user="${5:-}" pw_file="${6:-}"

  if "$PGREP_BIN" -f "$pattern" >/dev/null 2>&1; then
    local code
    code=$(http_code_of "$health_url" "$auth_user" "$pw_file")
    if [ "$code" = "200" ]; then
      emit "$name" "up"
      return 0
    fi
    echo "[$(ts)] ${name} 进程在运行但 HTTP=${code}，按 launchd 标签 ${label} 重启" >&2
  else
    echo "[$(ts)] $name 进程未在运行，按 launchd 标签 $label 拉起" >&2
  fi

  if [ "$DRY_RUN" = "1" ]; then
    emit "$name" "would_restart"
    return 0
  fi

  local ks_ok=1
  kickstart_label "$label" || ks_ok=0
  sleep "$SLEEP_SEC"

  if [ "$ks_ok" = "1" ] && "$PGREP_BIN" -f "$pattern" >/dev/null 2>&1; then
    local code2
    code2=$(http_code_of "$health_url" "$auth_user" "$pw_file")
    if [ "$code2" = "200" ]; then
      emit "$name" "restarted"
      chlog monitor-heal restart "$name 进程缺失或 HTTP 不健康，launchd kickstart 恢复" "$label"
      return 0
    fi
    echo "[$(ts)] ${name} 重启后 HTTP 仍返回 ${code2}" >&2
  fi

  emit "$name" "failed"
  return 1
}

rc=0
heal_process "prometheus" "prometheus-fleet/prometheus --config.file" "http://127.0.0.1:9091/-/healthy" "$PROM_LABEL" "$PROM_USER" "$PROM_PW_FILE" || rc=1
heal_process "grafana" "grafana/bin/grafana server" "http://127.0.0.1:3300/api/health" "$GRAF_LABEL" || rc=1

echo "monitor-heal: 完成"
exit "$rc"
