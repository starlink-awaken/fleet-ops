#!/bin/sh
# 一个调度周期,由 launchd 每 5 分钟调用。按本机身份分流:
#   hub     : 采集+告警 → 心跳核对 → (每小时)IPv6 暴露检查
#   非 hub  : 只核对本机负责的心跳,告警经 ssh 交给 hub 发(本机没有告警状态)
# 每一步独立:前一步失败不影响后一步,但会在日志里留下记录。
set -u
cd "$(dirname "$0")/.." || exit 2

CONF="${FLEET_OPS_CONFIG:-$HOME/.config/fleet-ops}"
STATE="${FLEET_OPS_STATE:-$HOME/.local/state/fleet-ops}"
ME=$(cat "$CONF/host" 2>/dev/null || true)
HUB=$(cat "$CONF/hub" 2>/dev/null || true)
mkdir -p "$STATE"
stamp() { date -u +%FT%TZ; }

# step JOB 命令…:执行并记一行结构化事件(ok/fail、耗时、退出码);返回原命令的退出码。
# 事件写入失败不影响任务本身。
step() {
  _job=$1; shift
  _t0=$(date +%s)
  "$@"; _rc=$?
  _dt=$(( $(date +%s) - _t0 ))
  if [ "$_rc" -eq 0 ]; then _st=ok; else _st=fail; fi
  uv run --script tools/events.py emit "$_job" "$_st" --duration "$_dt" --rc "$_rc" >/dev/null 2>&1 || true
  return "$_rc"
}

if [ -n "$HUB" ] && [ "$ME" != "$HUB" ]; then
  echo "$(stamp) == heartbeat (via hub $HUB)"
  step heartbeat uv run --script tools/heartbeat.py check --notify --hub "$HUB" || echo "$(stamp) heartbeat rc=$?"
  exit 0
fi

# 先补记已持久化的告警事件，采集本身仍保留独立回执。
step alert_recover uv run --script tools/notify.py recover || echo "$(stamp) alert_recover rc=$?"

echo "$(stamp) == collect"
step collect uv run --script tools/collect.py --notify || echo "$(stamp) collect rc=$?"

# 中枢自愈(2026-12-09): Serve 配置存于 tailscaled 运行时状态, 重启/升级后会丢失,
# 导致中枢在 tailnet 内失联。本步每个周期校验并在缺失时幂等重建。
# 仅中枢节点(unit-mac-03)承担, 其余节点脚本自动跳过(无 brew tailscaled)。
if [ -x "$HOME/Project/fleet-ops/tools/serve_guard.py" ] || [ -f "$HOME/Project/fleet-ops/tools/serve_guard.py" ]; then
  echo "$(stamp) == serve_guard"
  step serve_guard /opt/homebrew/bin/python3 "$HOME/Project/fleet-ops/tools/serve_guard.py" || \
    echo "$(stamp) serve_guard rc=$? (中枢 Serve 配置重建失败, 需人工介入)"
fi

echo "$(stamp) == heartbeat"
step heartbeat uv run --script tools/heartbeat.py check --notify || echo "$(stamp) heartbeat rc=$?"

echo "$(stamp) == derp_tls"
step derp_tls uv run --script tools/derp_tls_check.py --notify || echo "$(stamp) derp_tls rc=$?"

# 最小热备(2026-11-09, NETWORK-ARCHITECTURE §7 红②整改): 每 5min 把 state.json 快照推 bd-bj.
# mini 死时 bd-bj 手上有"事故现场"(最后已知全舰队状态), 看门狗告警+快照双兜底。
step snapshot_push sh -c "ssh -o BatchMode=yes -o ConnectTimeout=8 bd-bj 'mkdir -p ~/.fleet-ops/snapshot' && scp -o BatchMode=yes -o ConnectTimeout=8 -q '$STATE/state.json' bd-bj:.fleet-ops/snapshot/state.json"
_snap_rc=$?
# stamp 的命令替换会清掉 $?，所以退出码先存下来。
if [ "$_snap_rc" -ne 0 ]; then
  echo "$(stamp) snapshot_push rc=${_snap_rc} (bd-bj 不可达? 失败不阻主环)"
fi

# 暴露检查较慢(逐端口、逐探测点),每小时一次即可
marker="$STATE/.v6_exposure.last"
if [ ! -e "$marker" ] || [ -n "$(find "$marker" -mmin +60 2>/dev/null)" ]; then
  echo "$(stamp) == v6_exposure"
  step v6_exposure uv run --script tools/v6_exposure.py --notify --tolerate-unknown || echo "$(stamp) v6_exposure rc=$?"
  echo "$(stamp) == drift_check"
  step drift_check uv run --script tools/drift_check.py --notify || echo "$(stamp) drift_check rc=$?"
  echo "$(stamp) == schedule_check"
  step schedule_check uv run --script tools/schedule_check.py --notify || echo "$(stamp) schedule_check rc=$?"
  echo "$(stamp) == maintenance_check"
  step maintenance_check uv run --script tools/maintenance_check.py --summary || echo "$(stamp) maintenance_check rc=$?"
  echo "$(stamp) == events_pull"
  step events_pull uv run --script tools/events.py pull || echo "$(stamp) events_pull rc=$?"
  touch "$marker"
fi

# 既有 hub 调度末尾接收服务事件；只有配置了专用读取身份才启用。
incident_feed="$CONF/service-incidents.json"
if [ -f "$incident_feed" ]; then
  step service_incidents uv run --script tools/service_alert_feed.py --config "$incident_feed" || {
    incident_rc=$?
    echo "$(stamp) service_incidents rc=$incident_rc"
  }
fi
