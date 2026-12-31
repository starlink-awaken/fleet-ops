#!/bin/bash
# standby_supervisor.sh
#
# 保证 unit-mac-04 上的 **备用实例**（网关 upstream 的 backup 后端）处于运行状态。
# 幂等，可重复调用；cron 每 2 分钟调一次。
#
# 为什么需要这些实例（2026-12-22 创造者决定）：
#   网关 upstream 需要**活着**的备用后端（主 = unit-ops-01 / 100.111.221.105）。
#   备用位空缺时挂 backup 只是维持「有备用」的错觉（仓内既定口径：不把计划/候选写成正式运行完成）。
#
# 服务表（名称|脚本|端口）：
#   ops-console|tools/ops_console.py|18634
#   services-api|tools/services_api.py|18636
#   fleet-hub|tools/fleet_hub.py|18637
#
# ⚠ 这三个实例都是**只读面**（services-api 默认无 --allow-write；fleet-hub 只有 do_GET；
#   ops-console 是只读聚合面）⇒ 挂成网关 backup 不会产生写分歧。
#   观察台(18633) 与 hawkui(3000) **故意不在表里**：
#     · 观察台的代码与数据源（world_observatory 包 + genesis-ops 工作区）都不在 fleet-ops 仓
#       ⇒ 跨机数据面必然不一致（空/陈旧）⇒ 假绿比没备用更危险；
#     · hawkui 启动即每 45s SSH 扫全舰队采集（observation_warm_loop）⇒ 抖动 tailnet 上代价过大。
#   逐条实测与理由见 hosts/unit-mac-04/standby/README.md 与台账 §5.9 二十一。
#
# 为什么绑 tailnet IP 而不是「回环 + tailscale serve」：
#   网关 location 的 proxy_set_header Host 是**主**后端节点名（unit-ops-01...），
#   而 tailscale serve 按 Host 路由 ⇒ 回环+serve 会被判成「别的 Host」而 404。
#
# 为什么用 cron 而不是 launchd（别改回去）：
#   ① 用户域 LaunchAgent：**该机 0 个 console 用户登录时不加载**
#      （2026-12-18 重启复核实测：17 个用户域 LaunchAgent 全部没起来）；
#      非交互 SSH 会话里 launchctl bootstrap user/<uid> 报 EIO 5，gui/<uid> 域根本不存在。
#   ② 系统域 LaunchDaemon：需要 root；该机 sudo 要密码（无免密授权）⇒ 装不了。
#   ③ cron（com.vix.cron，系统守护进程，与登录会话无关）**在该机可用**。
#   ⇒ 无 root 前提下，cron 是本机唯一「无登录会话也生效」的监督机制。
#
# 升级路径（拿到 sudo 之后）：
#   改用系统域 LaunchDaemon（模板在 hosts/unit-mac-04/standby/），
#   然后从 crontab 摘掉本条目 —— 两者不要同时跑（会端口冲突）。
#
# 用法：
#   bash ~/Project/fleet-ops/scripts/standby_supervisor.sh
set -uo pipefail

APP_ROOT="${STANDBY_APP_ROOT:-$HOME/Project/fleet-ops}"
PY="${STANDBY_PY:-/usr/bin/python3}"
BIND_IP="${STANDBY_BIND_IP:-100.106.3.109}"
STATE="${STANDBY_STATE:-$HOME/.local/state/fleet-ops}"
LOGDIR="${STANDBY_LOGDIR:-$HOME/Library/Logs}"
if [ -n "${STANDBY_LSOF:-}" ]; then
  LSOF_BIN="$STANDBY_LSOF"
else
  LSOF_BIN="$(command -v lsof 2>/dev/null || true)"
  if [ -z "$LSOF_BIN" ] && [ -x /usr/sbin/lsof ]; then LSOF_BIN=/usr/sbin/lsof; fi
fi

# 服务表；可用 STANDBY_SERVICES 覆盖（名称|脚本|端口[|ENV=VAL,...[|health_path]]，分号分隔）⇒ 便于自动化测试。
# ⚠ 第 4 段是**按服务**的环境变量。
#   fleet-hub 需要它：备用机上 services-api 绑的是**自己的 tailnet IP**（不是回环），
#   而 fleet_hub.py 默认只认 127.0.0.1:18636 ⇒ 必须显式指过去（FLEET_HUB_API_BASE）。
# ⚠ 第 5 段为可选 HTTP 健康路径（默认 /healthz）：TCP 在听但 HTTP 假死的进程也要重启。
DEFAULT_SERVICES="ops-console|tools/ops_console.py|18634||/healthz;services-api|tools/services_api.py|18636|FLEET_HUB_API_BASE=http://100.106.3.109:18636|/v1/healthz;fleet-hub|tools/fleet_hub.py|18637|FLEET_HUB_API_BASE=http://100.106.3.109:18636|/healthz"
SERVICES="${STANDBY_SERVICES:-$DEFAULT_SERVICES}"

mkdir -p "$STATE" "$LOGDIR"

log() {
  echo "[$(date -u +%FT%TZ)] $*" >> "$LOGDIR/standby-supervisor.log"
}

# 该应用当前有哪些进程在跑（可移植：pgrep 排除自身，不会自匹配）
app_pids() {
  pgrep -f "$APP_ROOT/$1" 2>/dev/null | grep -v "^$$\$" || true
}

# 端口在不在监听。有 lsof 用 lsof（无副作用）；没有则退化为一次 /dev/tcp 连接探测。
port_listening() {
  if [ -n "$LSOF_BIN" ]; then
    "$LSOF_BIN" -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1
  else
    (exec 3<>"/dev/tcp/$BIND_IP/$1") 2>/dev/null
  fi
}

# 监听这个端口的进程**是不是本应用**。
# ⚠ 为什么必须查：只看「端口有没有人在听」会把**外来进程**当成自己的实例
#   （应用起不来 ⇒ 端口被别人占着 ⇒ 误报「已监听」⇒ 监督器以为一切正常）。
#   没有 lsof 时退化为「只要我们的进程还活着就算数」（可移植性优先）。
port_owned_by_us() {
  port="$1"; rel="$2"
  [ -n "$LSOF_BIN" ] || return 0
  ours="$(app_pids "$rel")"
  [ -n "$ours" ] || return 1
  for owner in $("$LSOF_BIN" -nP -iTCP:"$port" -sTCP:LISTEN -t 2>/dev/null); do
    for mine in $ours; do
      [ "$owner" = "$mine" ] && return 0
    done
  done
  return 1
}

kill_stale() {
  # 只清理确实是本服务的残留进程（按命令行里的脚本路径匹配）
  rel="$1"; name="$2"
  for p in $(app_pids "$rel"); do
    [ -n "$p" ] || continue
    cmd="$(ps -p "$p" -o command= 2>/dev/null || true)"
    case "$cmd" in
      *"$rel"*) kill "$p" 2>/dev/null || true ;;
      *) log "  [$name] pid=$p 不是本服务（$cmd），不处理" ;;
    esac
  done
  sleep 1
  for p in $(app_pids "$rel"); do
    [ -n "$p" ] || continue
    cmd="$(ps -p "$p" -o command= 2>/dev/null || true)"
    case "$cmd" in
      *"$rel"*) kill -9 "$p" 2>/dev/null || true ;;
    esac
  done
}

http_healthy() {
  port="$1"; hpath="$2"
  "$PY" - "$BIND_IP" "$port" "$hpath" <<'PYEOF'
import sys, urllib.request
host, port, path = sys.argv[1], sys.argv[2], sys.argv[3]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    with opener.open(f"http://{host}:{port}{path}", timeout=5) as r:
        sys.exit(0 if r.status == 200 else 1)
except Exception:
    sys.exit(1)
PYEOF
}

supervise_one() {
  name="$1"; rel="$2"; port="$3"; envs="${4:-}"; hpath="${5:-/healthz}"
  [ -n "$hpath" ] || hpath="/healthz"
  app="$APP_ROOT/$rel"
  pidfile="$STATE/$name-standby.pid"
  logfile="$LOGDIR/$name-standby.log"

  pids="$(app_pids "$rel")"
  if [ -n "$pids" ] && port_listening "$port" && port_owned_by_us "$port" "$rel"; then
    if http_healthy "$port" "$hpath"; then
      # 已经在跑且 HTTP 健康 ⇒ 什么都不做（幂等）；顺手把 pidfile 对齐
      printf '%s\n' "$pids" | head -n 1 > "$pidfile"
      return 0
    fi
    log "[$name] TCP $port 在听但 HTTP $hpath 不健康（疑似假死）⇒ 重启本服务"
  elif [ -n "$pids" ]; then
    log "[$name] 进程在但端口 $port 没在听 ⇒ 清理残留后重拉"
  fi

  if [ -n "$pids" ]; then
    kill_stale "$rel" "$name"
  fi

  if [ ! -f "$app" ]; then
    log "[$name] 应用不存在: $app"
    return 1
  fi

  cd "$APP_ROOT" || return 1
  # 按服务的环境变量（可选第 4 段：ENV=VAL,ENV2=VAL2）
  cmd=("$PY" "$app" --port "$port" --host "$BIND_IP")
  if [ -n "$envs" ]; then
    oldIFS="$IFS"; IFS=','
    for kv in $envs; do
      [ -n "$kv" ] || continue
      cmd=("env" "$kv" "${cmd[@]}")
    done
    IFS="$oldIFS"
  fi
  nohup "${cmd[@]}" >> "$logfile" 2>&1 &
  pid=$!
  echo "$pid" > "$pidfile"
  log "[$name] 已拉起 pid=$pid ($BIND_IP:$port)"

  i=0
  while [ "$i" -lt 15 ]; do
    i=$((i + 1))
    if ! kill -0 "$pid" 2>/dev/null; then
      log "[$name] 进程已退出（pid=$pid）⇒ 应用起不来，或端口被别的进程占着"
      break
    fi
    if port_listening "$port" && port_owned_by_us "$port" "$rel" && http_healthy "$port" "$hpath"; then
      log "[$name] ✓ $BIND_IP:$port 已监听且 HTTP 健康"
      return 0
    fi
    sleep 1
  done
  log "[$name] ⚠ 未能确认 $BIND_IP:$port HTTP 健康（pid=$pid）"
  return 1
}

rc=0
while IFS='|' read -r s_name s_rel s_port s_envs s_health; do
  [ -n "${s_name:-}" ] || continue
  [ -n "${s_rel:-}" ] || continue
  [ -n "${s_port:-}" ] || continue
  supervise_one "$s_name" "$s_rel" "$s_port" "${s_envs:-}" "${s_health:-/healthz}" || rc=1
done < <(echo "$SERVICES" | tr ';' '\n')
exit $rc
