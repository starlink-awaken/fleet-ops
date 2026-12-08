#!/usr/bin/env bash
# ts_proxy_watchdog.sh —— Tailscale 控制面代理 + 三条 SOCKS5 隧道的健康守护 (v2)
#
# 【故障背景】2026-12-08 13:00-14:40, 三条 SOCKS5 隧道全灭, 四台单位实验网 mac 同时掉出
# tailnet。实测钉死的因果链:
#   1) 触发源 = 我们自己的隧道重启风暴: 三条隧道 unit 原本 Restart=always + RestartSec=1
#      + StartLimitIntervalSec=0 => 每秒一次 root SSH 登录尝试, 持续数小时。
#   2) tencent-sv 侧腾讯云「云镜主机安全」据此判定暴力破解, 自动封禁我们的出口 IP
#      39.144.78.132: hids.log 实测 13:01:14 与 13:11:23 两次 task:add, ttl:7260 即 2 小时,
#      落地为 YJ-FIREWALL-INPUT 链里 tcp/22 与 udp/22 两条 REJECT => 客户端 Connection refused。
#   3) hk-vm 侧是另一种表现(无封禁): TCP 22 可连但 SSH 握手超时 => sshd 被高频连接压进
#      drop 状态。该机无 /var/log/secure、journald 也无 sshd 条目 => 取不到原始计数日志,
#      这一条是推断, 不是已证实的原文。
#   4) 代理把「隧道全断」放大成「控制面全灭」: 代理 ExecStart 带 --no-direct-fallback,
#      三条隧道全断时对每一笔请求返回 502; 而 exec-host-01 直连控制面本身是好的。
#
# 【今天已经踩过的坑 —— v2 的每条策略都由这两条教训推出】
#   A. 每秒重试 => 对端云镜封禁我们 2 小时。=> 隧道退避从 1 秒提到 30 秒(靠 drop-in 落地),
#      且 watchdog 自己绝不能成为「高频 SSH 登录」的制造者。
#   B. 重启风暴 => 对端 sshd 被压进 drop 状态。=> watchdog 主动重启必须带冷却时间,
#      否则 watchdog 的重启频率会叠加在 systemd 的自动恢复之上, 放大成新的风暴。
#
# 【v2 策略与依据】
#   P1 代理用端到端探测, 失败计数独立成文件。
#      依据: 2026-12-08 10:22-10:29 代理进程活着、日志却完全静默, 逐条探测 SOCKS 上行
#      发现不了这一面; 只有经代理自身发一次真实 CONNECT 请求才能发现。
#      代理是本机进程, 重启没有对外副作用 => 连续失败达阈值即可重启。
#      代理的失败计数与各条隧道的失败计数分文件存放 => 互不干扰。
#   P2 隧道不再无条件重启; 三个条件同时满足才重启 unit:
#      (a) 该 unit 当前 active。若 inactive/failed 则不碰 —— systemd 自己的
#          Restart=always + RestartSec=30 会恢复它, watchdog 叠加重启只会制造风暴。
#      (b) 该 unit 已经 active 满 120 秒。排除「正在 TCP 连接中、还没 bind 出 SOCKS
#          端口」的启动窗口 —— 这正是不重启也安全的理由。
#      (c) SOCKS 探测连续失败 >= 3 次(阈值常量化)。
#      另加: 同一 unit 两次 watchdog 主动重启之间至少间隔 300 秒(状态文件记时间戳),
#      对应教训 B。条件不满足时只打 WARN 说明为什么没重启, 不做任何动作。
#   P3 curl 取值口径: 用 `|| code=000` 覆盖, 而不是追加。
#      依据: curl 的 -w '%{http_code}' 在失败时已经输出 000; 再追加一个 000 会把两个
#      000 拼在一起, 所以必须用赋值覆盖而不是追加。
#   P4 健康判定沿用 200/301/302/307/308(控制面根路径实测返回 302)。
#   P5 本脚本不杀任何进程: 不做 pkill -f, 不碰不是自己启动的进程。
set -euo pipefail

STATE_DIR="/run/ts-proxy-watchdog"
mkdir -p "$STATE_DIR"

PROBE_URL="https://controlplane.tailscale.com/"
TIMEOUT_SEC=6

# 代理端到端探测的连续失败阈值(沿用 9923c25 的口径)
FAIL_THRESHOLD=2
# 隧道 SOCKS 探测的连续失败阈值(v2 新增, 常量化)
TUNNEL_FAIL_THRESHOLD=3
# 隧道 unit 至少要 active 满多少秒, 才允许 watchdog 主动重启它
TUNNEL_MIN_ACTIVE_SEC=120
# 同一 unit 两次 watchdog 主动重启之间的最小间隔(秒)
TUNNEL_MIN_RESTART_INTERVAL=300

# 代理自身的监听地址 (与 ts-controlplane-proxy.service 的 --bind 一致)
PROXY_PROBE_URL="http://127.0.0.1:17890"
PROXY_FAIL_FILE="${STATE_DIR}/ts-controlplane-proxy.service.fails"

log() {
  logger -t ts-proxy-watchdog "$*" || true
  printf '%s [ts-proxy-watchdog] %s\n' "$(date '+%F %T')" "$*"
}

# 健康码: 200/301/302/307/308
is_healthy_code() {
  [[ "$1" == "200" || "$1" == "301" || "$1" == "302" || "$1" == "307" || "$1" == "308" ]]
}

# 读计数文件: 缺文件 / 内容不是非负整数 一律当 0(set -e 下安全)
read_counter() {
  local file="$1" value=""
  if [[ -f "$file" ]]; then
    value="$(cat "$file" 2>/dev/null || true)"
  fi
  value="${value//[[:space:]]/}"
  [[ "$value" =~ ^[0-9]+$ ]] || value=0
  printf '%s' "$value"
}

# 写计数文件: 先写临时文件再 mv, 避免留下半截内容; 重复写同一个值是幂等的
write_counter() {
  local file="$1" value="$2"
  local tmp="${file}.tmp.$$"
  printf '%s\n' "$value" > "$tmp"
  mv -f "$tmp" "$file"
}

# 读「上次主动重启时间」(epoch 秒); 没有记录时返回非 0
read_restart_epoch() {
  local file="$1" value=""
  [[ -f "$file" ]] || return 1
  value="$(cat "$file" 2>/dev/null || true)"
  value="${value//[[:space:]]/}"
  [[ "$value" =~ ^[0-9]+$ ]] || return 1
  printf '%s' "$value"
}

# 记「本次主动重启时间」, 供冷却期判定使用
record_restart() {
  local file="$1" epoch="$2"
  local tmp="${file}.tmp.$$"
  printf '%s\n' "$epoch" > "$tmp"
  mv -f "$tmp" "$file"
}

# 该 unit 是否装在这台机上(装不上就跳过, 不做任何动作)
unit_installed() {
  local unit="$1" out=""
  out="$(systemctl list-unit-files "$unit" --no-legend 2>/dev/null || true)"
  [[ "$out" == *"$unit"* ]]
}

# unit 当前是否 active
unit_is_active() {
  systemctl is-active --quiet "$1" 2>/dev/null
}

# 把 "YYYY-MM-DD HH:MM:SS" 转成 epoch 秒。
# 优先 GNU date(-d), 退回 BSD date(-j -f); 两者都不行时返回非 0。
localtime_to_epoch() {
  local naive="$1" out=""
  if out="$(date -d "$naive" +%s 2>/dev/null)" && [[ -n "$out" ]]; then
    printf '%s' "$out"
    return 0
  fi
  if out="$(date -j -f "%Y-%m-%d %H:%M:%S" "$naive" +%s 2>/dev/null)" && [[ -n "$out" ]]; then
    printf '%s' "$out"
    return 0
  fi
  return 1
}

# unit 已经 active 了多少秒。
# 取 systemd 的 ActiveEnterTimestamp(本机 localtime) 与当前时间求差;
# 取不到(属性缺失 / 解析失败) => 返回非 0, 调用方按「证据不足」处理(不重启)。
unit_active_seconds() {
  local unit="$1" raw ts naive epoch now age
  raw="$(systemctl show "$unit" --property=ActiveEnterTimestamp 2>/dev/null || true)"
  ts="${raw#ActiveEnterTimestamp=}"
  ts="${ts## }"
  [[ -n "$ts" && "$ts" != "n/a" ]] || return 1
  # systemd 的时间戳形如 "Mon 2026-12-08 13:00:00 CST";
  # 只取日期与时分秒, 按本机 localtime 解析(watchdog 与 systemd 同机同 TZ)
  if [[ "$ts" =~ [0-9]{4}-[0-9]{2}-[0-9]{2}[[:space:]][0-9]{2}:[0-9]{2}:[0-9]{2} ]]; then
    naive="${BASH_REMATCH[0]}"
  else
    return 1
  fi
  epoch="$(localtime_to_epoch "$naive")" || return 1
  now="$(date +%s)"
  age=$((now - epoch))
  if (( age < 0 )); then
    age=0
  fi
  printf '%s' "$age"
}

# 代理进程本身不活跃 => 直接重启。
# 依据: 代理是本机进程, 重启没有对外副作用, 与隧道那条「不敢乱重启」的策略不同。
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
  if ! unit_installed "$unit"; then
    continue
  fi

  fail_file="$STATE_DIR/${unit}.fails"
  restart_file="$STATE_DIR/${unit}.restart_epoch"

  code="$(curl -sS --max-time "$TIMEOUT_SEC" --socks5-hostname "127.0.0.1:${port}" -o /dev/null -w '%{http_code}' "$PROBE_URL" 2>/dev/null)" || code=000
  [[ -n "$code" ]] || code=000

  if is_healthy_code "$code"; then
    if [[ -f "$fail_file" ]]; then
      rm -f "$fail_file"
      log "RECOVERED ${unit} (socks5:${port} HTTP ${code})"
    fi
    continue
  fi

  prev="$(read_counter "$fail_file")"
  curr=$((prev + 1))
  write_counter "$fail_file" "$curr"
  log "WARN ${unit} (socks5:${port} HTTP ${code}) consecutive_failures=${curr}/${TUNNEL_FAIL_THRESHOLD}"

  # ── v2 决策: 三个条件同时满足才重启, 外加同一 unit 的冷却期 ──
  reason=""
  age=""
  if ! unit_is_active "$unit"; then
    reason="unit 当前不是 active; 交回 systemd 自己的 Restart=always + RestartSec=30 恢复, watchdog 不叠加重启"
  elif ! age="$(unit_active_seconds "$unit")"; then
    reason="取不到 ActiveEnterTimestamp, 无法证明已 active 满 ${TUNNEL_MIN_ACTIVE_SEC}s; 不重启"
  elif (( age < TUNNEL_MIN_ACTIVE_SEC )); then
    reason="unit 仅 active ${age}s, 未满 ${TUNNEL_MIN_ACTIVE_SEC}s 启动窗口(隧道可能还在 TCP 连接中, 尚未 bind 出 SOCKS 端口); 不重启"
  elif (( curr < TUNNEL_FAIL_THRESHOLD )); then
    reason="连续失败 ${curr} 次, 未达阈值 ${TUNNEL_FAIL_THRESHOLD}; 不重启"
  fi

  if [[ -z "$reason" ]]; then
    now="$(date +%s)"
    last="$(read_restart_epoch "$restart_file" || echo 0)"
    delta=$((now - last))
    if (( delta < 0 )); then
      delta=0
    fi
    if (( last > 0 && delta < TUNNEL_MIN_RESTART_INTERVAL )); then
      reason="距上次 watchdog 主动重启仅 ${delta}s, 未满冷却期 ${TUNNEL_MIN_RESTART_INTERVAL}s; 不重启"
    fi
  fi

  if [[ -n "$reason" ]]; then
    log "WARN skip restart ${unit}: ${reason}"
    continue
  fi

  log "HEAL restarting ${unit} after ${curr} consecutive failures (active ${age}s)"
  if [[ "$unit" == "ts-proxy-tunnel-wg-hk.service" ]]; then
    systemctl is-active --quiet wg-quick@wg-tsproxy.service || systemctl restart wg-quick@wg-tsproxy.service || true
  fi
  systemctl restart "$unit" || true
  record_restart "$restart_file" "$(date +%s)"
  rm -f "$fail_file"
done

# ── 端到端代理探测 ────────────────────────────────────────────────────────
# 经代理自身发一次真实 CONNECT 请求(走 SOCKS 上行 ⇒ 控制面), 覆盖"进程活着但
# 请求处理链路 stall"的故障面。上面的逐条 SOCKS 探测无法发现这一类。
# 代理的失败计数单独一个文件 => 与隧道的失败计数互不干扰。
proxy_code="$(curl -sS --max-time "${TIMEOUT_SEC}" \
  --proxy "${PROXY_PROBE_URL}" \
  -o /dev/null -w '%{http_code}' \
  "${PROBE_URL}" 2>/dev/null)" || proxy_code=000
[[ -n "$proxy_code" ]] || proxy_code=000

if is_healthy_code "$proxy_code"; then
  if [[ -f "$PROXY_FAIL_FILE" ]]; then
    rm -f "$PROXY_FAIL_FILE"
    log "RECOVERED ts-controlplane-proxy.service (e2e HTTP ${proxy_code})"
  fi
else
  prev="$(read_counter "$PROXY_FAIL_FILE")"
  curr=$((prev + 1))
  write_counter "$PROXY_FAIL_FILE" "$curr"
  log "WARN ts-controlplane-proxy.service (e2e HTTP ${proxy_code}) consecutive_failures=${curr}/${FAIL_THRESHOLD}"
  if (( curr >= FAIL_THRESHOLD )); then
    log "HEAL restarting ts-controlplane-proxy.service after ${curr} consecutive e2e failures"
    systemctl restart ts-controlplane-proxy.service || true
    rm -f "$PROXY_FAIL_FILE"
  fi
fi
