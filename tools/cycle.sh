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
  # ⚠ 必须用与其它 step 相同的解释器（2026-12-13 实测）：
  # 原来写 `uv run --script`，但中枢上 **没有 uv** ⇒ 每个 step 的事件写入
  # 都以 rc=127 失败，而 `|| true` 把它咽掉 ⇒ jobs.jsonl 停写 13 小时
  # 却毫无迹象，task_inventory 于是把 15 个正常作业全判成 STALLED。
  # ⇒ 用绝对路径 python3.13（与 collect/serve_guard 一致），失败也留痕。
  # ⚠ fail-closed（codex 第三轮 2.5）：原来 stdout/stderr 全丢弃 + `|| true`
  #   ⇒ 事件写入失败无声缺失，jobs.jsonl 可静默停写（曾因此 15 个作业误判 STALLED）。
  #   修法：保留"不阻断主任务，返回原 rc"，但写入失败时把错误写 stderr。
  #   cycle 的 cron redirect 是 >>cycle.log 2>&1，stderr 会落盘可见。
  if ! /opt/homebrew/bin/python3.13 -B tools/events.py emit "$_job" "$_st" --duration "$_dt" --rc "$_rc" >/dev/null; then
    echo "$(stamp) [WARN] 事件写入失败 job=$_job st=$_st rc=$_rc ⇒ jobs.jsonl 可能缺记录，任务健康判定失真" >&2
  fi
  return "$_rc"
}

if [ -n "$HUB" ] && [ "$ME" != "$HUB" ]; then
  echo "$(stamp) == heartbeat (via hub $HUB)"
  step heartbeat /opt/homebrew/bin/python3.13 -B tools/heartbeat.py check --notify --hub "$HUB" || echo "$(stamp) heartbeat rc=$?"
  exit 0
fi

# ⚠ 2026-12-22 fail-closed(§0.91): 原来 HUB 为空时**跳过**上面那个分支, 继续往下
#   跑全量 collect —— 任何一台没配 ~/.config/fleet-ops/hub 的机器(例如 mbp)只要被
#   手工执行一次 cycle.sh, 就会对 42 台主机发起跨网 SSH 风暴, 且写进中枢的
#   state.json 造成假 down。⇒ HUB 缺失 = 本机角色未定, 直接拒绝执行。
if [ -z "$HUB" ]; then
  echo "$(stamp) == abort: 未配置 hub (缺 $CONF/hub) —— 拒绝执行采集/审计, 避免误当 hub" >&2
  exit 3
fi

# 单实例防重叠锁（2026-12-30）：crontab 每 5 分钟拉起，collect + tailscale_t0_audit 单轮常超 5 分钟，
# 无锁并发会互抢 SSH/IO 放大超时。用原子 mkdir 抢锁：活锁且未超 30min 上限时本轮直接 exit 0 跳过；
# 死锁或超 30min hung 上限用 mv 到唯一墓碑再删（避免误删并发新锁），绝不 kill 持锁进程。
CYCLE_MAX_LOCK_AGE=1800
LOCKDIR="$STATE/cycle.lock.d"
_acquire_cycle_lock() {
  _now=$(date +%s)
  if mkdir "$LOCKDIR" 2>/dev/null; then
    printf '%s %s\n' "$$" "$_now" > "$LOCKDIR/pid"
    return 0
  fi
  _line=$(cat "$LOCKDIR/pid" 2>/dev/null || true)
  _old_pid=${_line%% *}
  _start_ts=${_line#* }
  case "$_start_ts" in
    ''|*[!0-9]*) _start_ts=0 ;;
  esac
  _age=$(( _now - _start_ts ))
  if [ -n "$_old_pid" ] && kill -0 "$_old_pid" 2>/dev/null && [ "$_start_ts" -gt 0 ] && [ "$_age" -lt "$CYCLE_MAX_LOCK_AGE" ]; then
    echo "$(stamp) == skip: 上一轮 cycle 仍在运行 (pid=$_old_pid age=${_age}s)，跳过本次重叠触发"
    return 1
  fi
  echo "$(stamp) == cycle lock stale/hung (pid=${_old_pid:-none} age=${_age}s) —— 原子接管旧锁"
  _tomb="$STATE/.cycle.lock.stale.$$"
  if mv "$LOCKDIR" "$_tomb" 2>/dev/null; then
    rm -rf "$_tomb"
  fi
  if mkdir "$LOCKDIR" 2>/dev/null; then
    printf '%s %s\n' "$$" "$_now" > "$LOCKDIR/pid"
    return 0
  fi
  echo "$(stamp) == skip: cycle 锁竞争未抢到，跳过本次重叠触发"
  return 1
}
if ! _acquire_cycle_lock; then
  exit 0
fi
trap 'rm -rf "$LOCKDIR"' 0
trap 'exit 1' 1 2 15

# 单位有线探测使用独立回执。state.json 的云端快照维持原有范围。
if [ "$ME" = unit-mac-03 ] && [ "$HUB" = unit-mac-03 ]; then
  step unit_endpoint_health /opt/homebrew/bin/python3.13 -I -B \
    "$HOME/.local/lib/fleet-ops-readonly/unit_endpoint_health.py" --sample || \
    echo "$(stamp) unit_endpoint_health unavailable"
fi

# 先补记已持久化的告警事件，采集本身仍保留独立回执。
step alert_recover /opt/homebrew/bin/python3.13 -B tools/notify.py recover || echo "$(stamp) alert_recover rc=$?"

echo "$(stamp) == collect"
if [ "$ME" = unit-mac-03 ] && [ "$HUB" = unit-mac-03 ]; then
  # 中枢(M4 Pro)的采集必须用绝对路径的解释器直接跑, 不能经 uv 包装。
  # 2026-12-09 实测根因: launchd 拉起的 `uv run --script` 进程访问实验室网段
  # (192.168.77.0/24)会被系统拒绝(connect() ⇒ errno=65 EHOSTUNREACH)⇒ ⇒ 16 台 lab 机
  # 整体假 down ⇒ ⇒ 告警面被投影成 16 条 reach 假告警。
  # 同一台机、同一秒、同一个解释器二进制: 直接执行 ⇒ 全部可达; 经 uv 包装 ⇒ 全部 65
  # ⇒ ⇒ 变量是启动路径, 不是解释器身份、不是并发、不是目标机故障。
  # ⚠ 这条不变量由 tools/drift_check.py 的 collect-launch 检查项机器兜底
  #   (中枢每小时查一次, 拍平即 crit)⇒ ⇒ 不要只靠这行注释。
  step collect /opt/homebrew/bin/python3.13 -B tools/collect.py --notify || echo "$(stamp) collect rc=$?"
else
  step collect /opt/homebrew/bin/python3.13 -B tools/collect.py --notify || echo "$(stamp) collect rc=$?"
fi

# 中枢自愈(2026-12-09): Serve 配置存于 tailscaled 运行时状态, 重启/升级后会丢失,
# 导致中枢在 tailnet 内失联。本步每个周期校验并在缺失时幂等重建。
# 仅中枢节点(unit-mac-03)承担, 其余节点脚本自动跳过(本机无 serve 期望即 PASS)。
if [ -f "$HOME/Project/fleet-ops/tools/serve_guard.py" ]; then
  echo "$(stamp) == serve_guard"
  # 2026-12-10: 必须用 3.11+ 解释器。serve_guard 要读 TOML 注册表派生期望,
  # 而 /opt/homebrew/bin/python3 在本机是 3.9(无 tomllib/tomli) ⇒ 会以 rc=2 明确报
  # UNUSABLE(不静默放行)。与 collect 一致改用 python3.13。
  step serve_guard /opt/homebrew/bin/python3.13 -B "$HOME/Project/fleet-ops/tools/serve_guard.py" || \
    echo "$(stamp) serve_guard rc=$? (中枢 Serve 配置重建失败, 需人工介入)"
fi

# T0 Tailscale 控制面体检(2026-12-21): 复用中枢每 300s 主环，横向只读
# unit-hv-02/unit-nas-01/unit-hv-03/unit-net-01/unit-mac-01/03/04。
# 远端 SSH 不可达时记 UNKNOWN 并让 step 留下失败事件；不改远端配置。
if [ "$ME" = "unit-mac-03" ] && [ "$HUB" = "unit-mac-03" ]; then
  echo "$(stamp) == tailscale_t0_audit"
  step tailscale_t0_audit /bin/bash tools/audit-tailscaled-health.sh --fleet
  _ts_audit_rc=$?
  if [ "$_ts_audit_rc" -ne 0 ]; then
    echo "$(stamp) tailscale_t0_audit rc=${_ts_audit_rc} (节点状态可能 UNKNOWN，需查看 cycle.log)"
  fi
fi

echo "$(stamp) == heartbeat"
step heartbeat /opt/homebrew/bin/python3.13 -B tools/heartbeat.py check --notify || echo "$(stamp) heartbeat rc=$?"

echo "$(stamp) == derp_tls"
step derp_tls /opt/homebrew/bin/python3.13 -B tools/derp_tls_check.py --notify || echo "$(stamp) derp_tls rc=$?"

# 期望值 ↔ 控制台生效值的一致性核对(2026-12-09 进环)。
# ⚠ 以前这个工具只靠人记得手跑 ⇒ 漂移检测器不在环里就等于没有。
#   退出码: 1 = 控制台漂移(去改控制台) / 2 = 工具或期望值侧的问题(**不是**控制台漂移)
#   ⇒ 两种情况在告警里是**两个键**(derp-map-ssot / derp-map-tool)⇒ 不会把人引到错的方向。
echo "$(stamp) == derp_map"
step derp_map /opt/homebrew/bin/python3.13 -B tools/derp_map_check.py --notify || echo "$(stamp) derp_map rc=$?"

# 在册 DERP region ↔ 代理白名单的一致性核对(2026-12-21 进环, 台账 §0.88)。
# 背景: 新增 Region 906(tencent-light / 82.156.154.76)只改了 derp_map.toml,
#   没同步 ts_controlplane_proxy.py 的白名单 ⇒ 自家代理把自家 DERP 判 403
#   ⇒ 全舰队 Health 挂 "could not connect to Tencent-Light", 日志 233 次重试,
#   而 derper 本身 probe 200/0.2s 完全正常 ⇒ 这类问题必须机器抓, 不能靠人记。
# 退出码: 1 = 有不一致(去补白名单或清死条目); 2 = 配置/白名单读不出来
echo "$(stamp) == derp_allowlist"
step derp_allowlist /opt/homebrew/bin/python3.13 -B tools/derp_proxy_allowlist_check.py || \
  echo "$(stamp) derp_allowlist rc=$? (在册 DERP region 与代理白名单不一致, 见上面输出)"

# 最小热备(2026-11-09, NETWORK-ARCHITECTURE §7 红②整改): 每 5min 把 state.json 快照推 bd-bj.
# mini 死时 bd-bj 手上有"事故现场"(最后已知全舰队状态), 看门狗告警+快照双兜底。
step snapshot_push /opt/homebrew/bin/python3.13 -I -B /Users/xiamingxing/.local/share/work-agent/bd-bj-snapshot-writer.1TYMnHKQ/fleet_snapshot_sender.py "$STATE/state.json" --identity /Users/xiamingxing/.ssh/work-agent-bd-bj-snapshot.CDftYleV/id_ed25519 --known-hosts /Users/xiamingxing/.ssh/work-agent-bd-bj-snapshot.CDftYleV/known_hosts
_snap_rc=$?
# stamp 的命令替换会清掉 $?，所以退出码先存下来。
if [ "$_snap_rc" -ne 0 ]; then
  echo "$(stamp) snapshot_push rc=${_snap_rc} (bd-bj 不可达? 失败不阻主环)"
fi

# 暴露检查较慢(逐端口、逐探测点),每小时一次即可
marker="$STATE/.v6_exposure.last"
if [ ! -e "$marker" ] || [ -n "$(find "$marker" -mmin +60 2>/dev/null)" ]; then
  echo "$(stamp) == v6_exposure"
  step v6_exposure /opt/homebrew/bin/python3.13 -B tools/v6_exposure.py --notify --tolerate-unknown --fixed-vantages-dir /Users/xiamingxing/.local/share/work-agent/fleet-v6-fixed.g499K3li || echo "$(stamp) v6_exposure rc=$?"
  echo "$(stamp) == schedule_check"
  step schedule_check /opt/homebrew/bin/python3.13 -B tools/schedule_check.py --notify || echo "$(stamp) schedule_check rc=$?"
  echo "$(stamp) == maintenance_check"
  step maintenance_check /opt/homebrew/bin/python3.13 -B tools/maintenance_check.py --summary || echo "$(stamp) maintenance_check rc=$?"
  echo "$(stamp) == events_pull"
  step events_pull /opt/homebrew/bin/python3.13 -B tools/events.py pull || echo "$(stamp) events_pull rc=$?"
  touch "$marker"
fi

# drift_check 独立于 v6_exposure 的节流（2026-12-13 修）：
# 它做的是「中枢 crontab ↔ 清单」这类**治理对账**，而 crontab 告警的 resolve
# 依赖它运行。此前它被绑在上面那个 60 分钟条件块里 ⇒ 实际每小时才跑一次
# ⇒ 中间产生的 crontab 告警无人 resolve（实测：两条 undeclared 长期 firing）。
# uv 在部分环境下会超时（实测 >150s），故优先直调 python3.13。
echo "$(stamp) == drift_check"
if [ -x /opt/homebrew/bin/python3.13 ]; then
  step drift_check /opt/homebrew/bin/python3.13 -B tools/drift_check.py --notify || echo "$(stamp) drift_check rc=$?"
else
  step drift_check /opt/homebrew/bin/python3.13 -B tools/drift_check.py --notify || echo "$(stamp) drift_check rc=$?"
fi

# 既有 hub 调度末尾接收服务事件；只有配置了专用读取身份才启用。
incident_feed="$CONF/service-incidents.json"
if [ -f "$incident_feed" ]; then
  step service_incidents /opt/homebrew/bin/python3.13 -B tools/service_alert_feed.py --config "$incident_feed" || {
    incident_rc=$?
    echo "$(stamp) service_incidents rc=$incident_rc"
  }
fi

# A/B 服务健康只由当前权威采集写者采样，其他 hub 不创建第二份状态或告警。
if [ "$ME" = unit-mac-03 ] && [ "$HUB" = unit-mac-03 ]; then
  step service_health /opt/homebrew/bin/python3.13 -I -B tools/service_health_monitor.py \
    --trust-dir "$STATE/service-health-trust" --output "$STATE/service-health/service-health.json" || \
    echo "$(stamp) service_health sample or alert delivery unavailable"
fi
