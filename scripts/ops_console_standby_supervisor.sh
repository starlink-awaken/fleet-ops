#!/bin/bash
# ops_console_standby_supervisor.sh
#
# 保证 unit-mac-04 上的 **ops-console 备用实例**（18634）处于运行状态。幂等，可重复调用。
#
# 为什么需要这个实例（2026-12-22 创造者决定）：
#   网关 upstream ops_console_be 需要一个**活着的**备用后端（主 = unit-ops-01）。
#   2026-12-21 从网关视角实测：该机 18633/18634/18636/18637/3000/3001 全无监听
#   ⇒ 那时 BACKENDS 里不能挂 backup（挂死备只是"有备用"的错觉）。
#
# 为什么用 cron 而不是 launchd（重要，别改回去）：
#   ① 用户域 LaunchAgent：**该机 0 个 console 用户登录时不加载**
#      （2026-12-18 重启复核实测，17 个用户域 LaunchAgent 全部没起来）
#      ⇒ 非交互 SSH 会话里 launchctl bootstrap user/<uid> 会 EIO 5，
#        gui/<uid> 域根本不存在 ⇒ 用户域方案在本机不成立。
#   ② 系统域 LaunchDaemon：需要 root；该机 sudo 要密码（无免密授权）
#      ⇒ 没有 root 就装不了。
#   ③ cron（com.vix.cron，系统守护进程，与登录会话无关）**在该机可用**，
#      且已有先例（用户 crontab 里已有 daily_patrol.py）。
#   ⇒ 无 root 前提下，cron 是本机唯一"无登录会话也生效"的监督机制。
#
# 升级路径（拿到 sudo 之后）：
#   改用系统域 LaunchDaemon（模板 hosts/unit-mac-04/standby/com.fleetops.ops-console-standby.plist.tmpl，
#   以 UserName=<用户> 运行），然后从 crontab 摘掉本条目 —— 两者不要同时跑（会端口冲突）。
#
# 用法（cron 每 2 分钟调用一次；也可手工调用）：
#   bash ~/Project/fleet-ops/scripts/ops_console_standby_supervisor.sh
set -uo pipefail

APP="$HOME/Project/fleet-ops/tools/ops_console.py"
PY="/usr/bin/python3"
PORT="18634"
BIND_IP="100.106.3.109"
STATE="$HOME/.local/state/fleet-ops"
PIDFILE="$STATE/ops-console-standby.pid"
LOGDIR="$HOME/Library/Logs"
LOG="$LOGDIR/ops-console-standby.log"

mkdir -p "$STATE" "$LOGDIR"

log() {
  echo "[$(date -u +%FT%TZ)] $*" >> "$LOG"
}

port_listening() {
  /usr/sbin/lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1
}

running_pid() {
  [ -f "$PIDFILE" ] || return 1
  pid="$(cat "$PIDFILE" 2>/dev/null || true)"
  [ -n "$pid" ] || return 1
  kill -0 "$pid" 2>/dev/null || return 1
  echo "$pid"
  return 0
}

# 已经在跑 → 什么都不做（幂等）
if running_pid >/dev/null && port_listening; then
  exit 0
fi

# 端口被占但 pidfile 失效（陈旧 pidfile / 崩溃残留）→ 只清掉确实是本服务的进程
if port_listening; then
  log "端口 $PORT 有监听但 pidfile 无效 → 清理本服务的残留进程"
  /usr/sbin/lsof -nP -iTCP:"$PORT" -sTCP:LISTEN -t 2>/dev/null | while read -r p; do
    [ -n "$p" ] || continue
    cmd="$(ps -p "$p" -o command= 2>/dev/null || true)"
    case "$cmd" in
      *ops_console.py*) kill "$p" 2>/dev/null || true ;;
      *) log "  pid=$p 不是本服务（$cmd），不处理" ;;
    esac
  done
  sleep 1
fi

if [ ! -f "$APP" ]; then
  log "应用不存在: $APP"
  exit 1
fi

nohup "$PY" "$APP" --port "$PORT" --host "$BIND_IP" >> "$LOG" 2>&1 &
pid=$!
echo "$pid" > "$PIDFILE"
log "已拉起 ops-console standby pid=$pid ($BIND_IP:$PORT)"

i=0
while [ "$i" -lt 15 ]; do
  i=$((i + 1))
  if port_listening; then
    log "✓ $BIND_IP:$PORT 已监听"
    exit 0
  fi
  sleep 1
done

log "⚠ 15s 内端口未监听（pid=$pid）"
exit 1
