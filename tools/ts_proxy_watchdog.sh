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
#
# 【v3 新增 —— WireGuard 会话停滞检测】
#   2026-12-08 16:0x 实测发现的盲区:
#   1) wg-quick@wg-tsproxy 是 **oneshot 型 unit**, 稳态 ActiveState=active + SubState=exited
#      ⇒ `systemctl is-active wg-quick@wg-tsproxy` **永远为真**
#      ⇒ v2 里那行「先 is-active 再决定要不要拉 wg-quick」的守卫, 其重启分支
#        **永远不会执行**(这是一个一直存在但从未生效的守卫)。
#   2) WG 会话真的停住时, 隧道侧的表现是 SSH over WG 建不起来
#      (实测 `ssh: connect to host 10.200.77.1 port 22: Connection timed out`),
#      ⇒ 光重启隧道 unit 救不回来, 唯一有效的自愈是**重启 wg-quick@wg-tsproxy 本身**。
#   3) 而隧道 unit 非 active 时 watchdog 按 P2 交回 systemd ⇒ systemd 把隧道重启
#      多少次都建不起连接 ⇒ 必须有一段**不依赖隧道 unit 状态**的 WG 自愈。
#
#   ⚠ 判据为什么不用「latest handshake 变旧」:
#      persistent keepalive(每 15s)发的空包**不刷新** handshake 时间戳,
#      只有 rekey(REKEY_TIMEOUT=120s)才刷新 ⇒ 稳态就会显示「1~2 分钟前」⇒ 会持续误报。
#      ⇒ 判据 = 「handshake 超过 WG_HANDSHAKE_STALE_SEC 未刷新」**且**
#        「transfer 字节数在观测窗口内没有增长」(keepalive 心跳缺失)。
#   ⚠ 取不到观测(wg 命令缺失/接口不存在/输出异常)= **证据不足 ⇒ 判「未知」而不是「死」**
#      ⇒ 绝不重启(fail-safe)。宁可漏修一次, 不可误杀正在工作的会话。
# 【v4 新增 —— 判据从「unit active」改成「端口在听 + e2e 探针」, 并加「站点出口可达性」闸】
#   ⚠⚠⚥ 2026-12-18 16:4x 真机事故(单位站整站断网)暴露的盲区:
#     三条隧道 unit `systemctl is-active` 全是 **active**, 但 `ss -ltn` 里
#     **17891/17892/17893 三个 SOCKS 端口一个都没在听** ——
#     ssh 进程卡在「连接超时 → exit 255 → Restart=always」循环里,
#     systemd 认为它 active, 旧判据(P2 的 (a) 条件)因此认为「交给 systemd 就行」,
#     可实际**端口根本没起** ⇒ 「active」是假绿。
#   更糟的一层: 旧判据里「SOCKS 探测失败 + unit active 满 120s」会触发 watchdog
#   **主动 restart** ⇒ 而站点**根本没有出口**时, SSH 连 VPS 都到不了,
#   每 300s 一次的重启**永远不可能成功** ⇒⇒ 站点无出口期间就是一场
#   「永不可能成功的重启风暴」(2026-12-08 触发腾讯云云镜封 IP 的同款形状)。
#
#   v4 的两条新判据:
#     (1) **站点出口可达性**(DNS 无关的 IP 字面量探针):
#         出口不可达 ⇒ 任何重启都不可能成功 ⇒ **一律不重启**(隧道与代理都是),
#         只报事实。这条直接掐死「无出口期间的重启风暴」复发路径。
#     (2) **端口在听**(复用同一次 curl SOCKS 探针的退出码, 不做第二次连接):
#         unit active ≠ 端口在听 ⇒ 两者必须分开探、分开报,
#         否则「active 但服务没起」会被含糊成一句「SOCKS 探测失败」而看不出病根。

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

# ── WireGuard 会话停滞判定参数(v3 新增) ─────────────────────────────
# ⚠ handshake 超过多少秒未刷新即视为陈旧。
#   稳态下 rekey 周期是 120s ⇒ 正常值落在 0~130s, 取 180s 留足余量。
WG_HANDSHAKE_STALE_SEC=180
# 一轮停滞判定的观测窗口(秒): 窗口内 transfer 字节数必须增长, 否则视为心跳缺失
WG_STALL_WINDOW_SEC=180
# 连续多少轮判定停滞才动手
WG_STALL_THRESHOLD=2
# 两次 wg-quick 主动重启之间的最小间隔(秒)
WG_MIN_RESTART_INTERVAL=600

# WG 会话停滞的计数与观测状态文件
WG_STALL_FILE="${STATE_DIR}/wg-session.stall.fails"
WG_OBS_FILE="${STATE_DIR}/wg-session.observation"
WG_RESTART_FILE="${STATE_DIR}/wg-quick@wg-tsproxy.service.restart_epoch"

# 代理自身的监听地址 (与 ts-controlplane-proxy.service 的 --bind 一致)
PROXY_PROBE_URL="http://127.0.0.1:17890"
PROXY_FAIL_FILE="${STATE_DIR}/ts-controlplane-proxy.service.fails"
PROXY_RESTART_FILE="${STATE_DIR}/ts-controlplane-proxy.service.restart_epoch"
PROXY_MIN_RESTART_INTERVAL="${TS_PROXY_MIN_RESTART_INTERVAL_SEC:-300}"
# v4: 站点出口探针。
# ⚠ 必须用 **IP 字面量**, 不能用域名: 2026-12-18 实测单位站的 DNS 已经坏了
#   (对任意域名返回损坏应答) ⇒ 若用域名探针, DNS 坏会被误判成「出口不可达」,
#   而真实故障是 DNS 坏 —— 两者必须分开判。
#   判据: 拿到**非 000** 的 HTTP 码即说明 TCP 连上了(223.5.5.5 会回 404)。
SITE_EGRESS_PROBE_URL="${SITE_EGRESS_PROBE_URL:-http://223.5.5.5/}"
# 备用纯 IP 字面量探针（继续避开域名，防站点 DNS 故障被误判成出口断）：
# 任一出口探针返回非 000（TCP 连通）即证明本机有工作出口，防止单个探针 IP 被限速/丢包时误判全站无出口而不敢自愈。
SITE_EGRESS_PROBE_FALLBACK_URLS="${SITE_EGRESS_PROBE_FALLBACK_URLS:-http://119.29.29.29/}"
SITE_EGRESS_PROBE_TIMEOUT=4

log() {
  logger -t ts-proxy-watchdog "$*" || true
  printf '%s [ts-proxy-watchdog] %s\n' "$(date '+%F %T')" "$*"
}

# ── 退役标记 ──────────────────────────────────────────────────────────────
# 看门狗的职责是「把该活的东西救活」; 但代理一旦被**刻意**停掉(退役 / 换实现),
# 再被看门狗拉起来就是**制造黑洞**。
# ⚠⚠⚥ 2026-12-10 真机事故(unit-ops-01 / 192.168.77.31):
#   那台机上跑着一个旧构建的代理实例, **没有任何上游** —— 它声明的上游 SOCKS 端口
#   (17891/17893) 从来没真正监听过(隧道 unit 显示 active, 实际 SSH 一直
#   「connect to host 10.200.77.1 port 22: Connection timed out」⇒ 站点无 WAN)
#   ⇒ 端口开着但一律 000 ⇒ **纯黑洞**。把它 stop+disable 之后, 本机的
#   ts-proxy-watchdog.timer(每 2 分钟)又把它拉了起来 ⇒ 站点有一半机器指着它
#   ⇒ 集体掉线。⇒ 根因不是「停错了」, 而是**看门狗不懂「退役」**。
# ⇒ 退役必须留下**机器可读**的标记: 看门狗见到标记就什么都不做并正常退出。
#   · 标记路径默认 /etc/ts-controlplane-proxy.retired, 可用 TS_PROXY_RETIRED_MARKER 覆盖
#     (测试与多实例场景用);
#   · **放行即生效, 删除即恢复** —— 退役与恢复都是显式动作, 不靠 systemd 的
#     enabled/disabled 状态去猜(实测 v1 看门狗就是靠「inactive 就重启」把代理复活了)。
RETIRED_MARKER="${TS_PROXY_RETIRED_MARKER:-/etc/ts-controlplane-proxy.retired}"

# ⚠ 这个判定必须排在**所有**自愈动作之前: 退役机上的代理、隧道、WG 一律不动。
if [[ -f "$RETIRED_MARKER" ]]; then
  log "RETIRED 本机代理已退役(标记 ${RETIRED_MARKER})⇒ 看门狗不拉起任何代理/隧道/WG"
  exit 0
fi

# 健康码: 200/301/302/307/308
is_healthy_code() {
  [[ "$1" == "200" || "$1" == "301" || "$1" == "302" || "$1" == "307" || "$1" == "308" ]]
}

# ── v4 判据①: 站点出口可达性 ─────────────────────────────────────────────
# 出口不可达 ⇒ 重启隧道/代理都**不可能成功** ⇒ 一律不动作(只报事实)。
# ⚠ fail-safe: 探针本身失败(curl 不在 / 网络栈异常)也会落到 000 ⇒ 判「不可达」
#   ⇒ 不动作。宁可漏修一次, 不可在站点无出口时制造重启风暴。
SITE_EGRESS_CODE="000"
SITE_EGRESS_OK=0
site_egress_reachable() {
  local code u
  for u in "$SITE_EGRESS_PROBE_URL" $SITE_EGRESS_PROBE_FALLBACK_URLS; do
    code="$(curl -sS --noproxy '*' --connect-timeout 3 --max-time "$SITE_EGRESS_PROBE_TIMEOUT" \
      -o /dev/null -w '%{http_code}' "$u" 2>/dev/null)" || code=000
    [[ -n "$code" ]] || code=000
    SITE_EGRESS_CODE="$code"
    if [[ "$code" != "000" ]]; then
      if [[ "$u" != "$SITE_EGRESS_PROBE_URL" ]]; then
        log "INFO 主出口探针不可达但备用探针 $u 可达 (HTTP $code) ⇒ 出口判可达"
      fi
      return 0
    fi
  done
  return 1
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
#
# ⚠ 这里用 `systemctl show -p LoadState` 判定, **不用** `list-unit-files`:
#   wg-quick@wg-tsproxy 是 **模板实例**, 实测 `systemctl list-unit-files
#   "wg-quick@wg-tsproxy.service" --no-legend` 返回**空且 exit 1**(模板实例不在
#   list-unit-files 里列出), 而 `list-units` / `show` 都能看到它
#   ⇒ 用 list-unit-files 会把「模板实例」误判成「没装」⇒ 整段检测被静默跳过。
#   ⚠ 这个坑是**真机干跑**才暴露的: 测试里的假 systemctl 对 list-unit-files 永远
#     返回 "<unit> enabled", 所以单测测不出来。
unit_installed() {
  local unit="$1" state=""
  state="$(systemctl show "$unit" --property=LoadState 2>/dev/null || true)"
  [[ "$state" == "LoadState=loaded" ]]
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

# ── v4: 先探一次站点出口可达性(隧道段与代理段共用同一个结论) ──────────────
if site_egress_reachable; then
  SITE_EGRESS_OK=1
  log "INFO 站点出口可达 (${SITE_EGRESS_PROBE_URL} HTTP ${SITE_EGRESS_CODE})"
else
  SITE_EGRESS_OK=0
  log "WARN 站点出口不可达 (${SITE_EGRESS_PROBE_URL} HTTP ${SITE_EGRESS_CODE}) ⇒ 本轮不重启任何隧道/代理(重启也不可能成功)"
fi

# ── WireGuard 会话观测(v3) ────────────────────────────────────────────
# 读 wg 会话观测值 ⇒ "<handshake_epoch> <rx_bytes> <tx_bytes>"
# 取不到(wg 命令缺失 / 接口不存在 / 输出无法解析)⇒ 返回非 0 ⇒ 调用方按「证据不足」处理。
#
# ⚠ `wg show <iface> dump` 的格式:
#   第 1 行 = 接口自己: <private-key> <listen-port> <fwmark>
#   第 2 行起 = 每个 peer: <pubkey> <preshared> <endpoint> <allowed-ips>
#               <latest-handshake> <rx> <tx> <persistent-keepalive>
#   ⇒ 取第一个 peer 的第 5/6/7 字段。
wg_session_snapshot() {
  local iface="$1" peer hs rx tx
  command -v wg >/dev/null 2>&1 || return 1
  peer="$(wg show "$iface" dump 2>/dev/null | awk 'NR>1 {print; exit}')" || return 1
  [[ -n "$peer" ]] || return 1
  hs="$(printf '%s\n' "$peer" | awk '{print $5}')"
  rx="$(printf '%s\n' "$peer" | awk '{print $6}')"
  tx="$(printf '%s\n' "$peer" | awk '{print $7}')"
  [[ "$hs" =~ ^[0-9]+$ ]] || return 1
  [[ "$rx" =~ ^[0-9]+$ ]] || return 1
  [[ "$tx" =~ ^[0-9]+$ ]] || return 1
  printf '%s %s %s' "$hs" "$rx" "$tx"
}

# 读上次观测到的 "(epoch, total_bytes)" ⇒ "<epoch> <total>"
# 没有记录 / 内容不合法 ⇒ 返回非 0
read_wg_observation() {
  local file="$1" value=""
  [[ -f "$file" ]] || return 1
  value="$(cat "$file" 2>/dev/null || true)"
  value="${value//$'\n'/ }"
  value="${value//[[:space:]]/ }"
  [[ "$value" =~ ^[0-9]+[[:space:]]+[0-9]+$ ]] || return 1
  printf '%s' "$value"
}

# 记本次观测到的 "(epoch, total_bytes)"
write_wg_observation() {
  local file="$1" epoch="$2" total="$3"
  # ⚠ 必须拆成两条 local: bash 3.2(macOS 自带)下同一条 local 里引用刚定义的变量
  #   会报 "file: unbound variable"(既有 write_counter / record_restart 也是这么写的)。
  local tmp="${file}.tmp.$$"
  printf '%s %s\n' "$epoch" "$total" > "$tmp"
  mv -f "$tmp" "$file"
}

# 现在能不能重启 wg-quick ⇒ 返回 0 = 可以; 返回 1 = 不可以(原因写进 WG_SKIP_REASON)
wg_restart_allowed() {
  local now="$1" last delta
  last="$(read_restart_epoch "$WG_RESTART_FILE" || echo 0)"
  delta=$((now - last))
  if (( delta < 0 )); then
    delta=0
  fi
  if [[ "$last" == "0" ]] || (( delta >= WG_MIN_RESTART_INTERVAL )); then
    return 0
  fi
  WG_SKIP_REASON="距上次重启 wg-quick@wg-tsproxy.service 仅 ${delta}s, 未满冷却期 ${WG_MIN_RESTART_INTERVAL}s"
  return 1
}

# ── WireGuard 会话停滞检测(v3) ───────────────────────────────────────
# ⚠ 这一段**刻意不依赖隧道 unit 的状态**: 隧道 unit 非 active 时 watchdog 按 P2
#   交回 systemd, 但若 WG 会话本身死了, systemd 把隧道重启一百次也建不起连接
#   ⇒ 必须有一段独立于隧道状态的 WG 自愈。
#
# ⚠ 判据(两个条件同时成立才算停滞):
#   (a) 观测窗口(>= WG_STALL_WINDOW_SEC)内 **rx** 字节数**没有增长** —— 对端不再回包;
#   (b) handshake 距今**超过** WG_HANDSHAKE_STALE_SEC 未刷新 —— rekey 也停了。
#   单看 (b) 会误报(keepalive 不刷新 handshake); 单看 (a) 会在窗口太短时误报。
#
# ⚠ 为什么只看 rx 不看 tx(这是本判据最容易踩的坑):
#   persistent keepalive 是**本机主动发出**的 ⇒ tx 每 15s 必然增长。
#   ⇒ 用 rx+tx 的总量判断「流量还在走」会**永远判定为活着**, 停滞永远测不出来。
#   ⇒ 必须看 rx: 只有对端确认/回包才会让 rx 增长。
#
# ⚠ fail-safe: 取不到观测 ⇒ 判「未知」而不是「死」⇒ 不重启, 只在有过停滞计数时记一条 WARN。
# 注: 曾有一个 write-only 的 WG_SESSION_STALLED 标志(置 1/0 但无人读取, shellcheck SC2034);
#     停滞结论已完整体现在日志 + 计数文件里, 直接移除该死变量。
WG_SKIP_REASON=""
wg_snapshot=""
if unit_installed "wg-quick@wg-tsproxy.service"; then
  wg_snapshot="$(wg_session_snapshot "wg-tsproxy" || true)"
  if [[ -z "$wg_snapshot" ]]; then
    if [[ -f "$WG_STALL_FILE" ]]; then
      rm -f "$WG_STALL_FILE"
      log "WARN wg session wg-tsproxy: 取不到会话观测(wg 缺失/接口不存在/输出异常), 证据不足, 不判定停滞, 不重启 wg-quick@wg-tsproxy.service"
    fi
  else
    # tx 仅用于校验输出完整性(见 350 行注释: 判据只看 rx); 不参与判定, 故用 _ 前缀
    # 规避 SC2034(未使用变量), 保留 read 三字段的结构以防 rx 串位。
    read -r wg_hs wg_rx _wg_tx <<<"$wg_snapshot"
    wg_total="$wg_rx"
    wg_now="$(date +%s)"
    wg_prev=""
    if wg_prev="$(read_wg_observation "$WG_OBS_FILE")"; then
      wg_prev_epoch="${wg_prev%% *}"
      wg_prev_total="${wg_prev##* }"
      wg_elapsed=$((wg_now - wg_prev_epoch))
      wg_hs_age=$((wg_now - wg_hs))
      if (( wg_elapsed >= WG_STALL_WINDOW_SEC )); then
        if (( wg_total > wg_prev_total )); then
          # rx 在增长 ⇒ 对端还在回包 ⇒ 会话是活的
          if [[ -f "$WG_STALL_FILE" ]]; then
            rm -f "$WG_STALL_FILE"
            log "RECOVERED wg session wg-tsproxy (rx 增长 ${wg_prev_total} -> ${wg_total})"
          fi
        elif (( wg_hs_age >= WG_HANDSHAKE_STALE_SEC )); then
          wg_stall_prev="$(read_counter "$WG_STALL_FILE")"
          wg_stall_curr=$((wg_stall_prev + 1))
          write_counter "$WG_STALL_FILE" "$wg_stall_curr"
          log "WARN wg session wg-tsproxy 停滞(handshake 已 ${wg_hs_age}s 未刷新, rx 在 ${wg_elapsed}s 窗口内无增长 ${wg_prev_total} -> ${wg_total}) consecutive_failures=${wg_stall_curr}/${WG_STALL_THRESHOLD}"
          if (( wg_stall_curr >= WG_STALL_THRESHOLD )); then
            if wg_restart_allowed "$wg_now"; then
              log "HEAL restarting wg-quick@wg-tsproxy.service: WG 会话停滞 ${wg_stall_curr} 轮(隧道重连救不回来, 必须重拉底层)"
              systemctl restart wg-quick@wg-tsproxy.service || logger -t ts-proxy-watchdog "ERR restart wg-quick rc=$?"
              record_restart "$WG_RESTART_FILE" "$wg_now"
              rm -f "$WG_STALL_FILE"
            else
              log "WARN skip restart wg-quick@wg-tsproxy.service: ${WG_SKIP_REASON}"
            fi
          fi
        fi
      fi
    fi
    # 本轮观测落盘, 下一轮以它为比较基准(滑动窗口)
    write_wg_observation "$WG_OBS_FILE" "$wg_now" "$wg_total"
  fi
fi

# 代理进程本身不活跃 => 直接重启。
# 依据: 代理是本机进程, 重启没有对外副作用, 与隧道那条「不敢乱重启」的策略不同。
# ⚠⚠⚥ 但这条正是 2026-12-10 事故里**复活黑洞代理**的那一刀(v1 看门狗在 .31 上
#   每 2 分钟把被刻意停掉的代理拉回来)⇒ 本机代理一旦退役, 脚本在上面的
#   「退役标记」段就已经 exit 0 ⇒ **永远走不到这里**。别删那个标记判定。
if ! systemctl is-active --quiet ts-controlplane-proxy.service; then
  log "ts-controlplane-proxy.service inactive; restarting"
  systemctl restart ts-controlplane-proxy.service || logger -t ts-proxy-watchdog "ERR restart ts-controlplane-proxy rc=$?"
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

  # ── v4 判据: 端口在听 + e2e 探针(同一次连接尝试同时给出两个事实) ─────────
  # ⚠ unit active ≠ 端口在听: 2026-12-18 实测三条隧道 unit 全 active,
  #   而 17891/17892/17893 一个都没在听 ⇒ 「active」是假绿, 必须把端口状态单独报出来。
  # ⚠ 端口状态**不再单独探测**(曾用 bash /dev/tcp 独立连一次):
  #   独立探针在端口被丢包或 accept 队列积压时会**阻塞到系统连接超时**
  #   ⇒ 2026-12-18 实测让 watchdog 整轮挂起 120s(它每分钟跑一次, 不可接受)。
  # ⇒ 改为复用**同一次 curl SOCKS 探针的退出码**(已被 --max-time 兜住):
  #     7  = CURLE_COULDNT_CONNECT ⇒ 该端口根本没有监听 ⇒ 端口未监听
  #     97 = 代理握手失败 / 28 = 超时 / 0 = 成功 ⇒ 连上了 ⇒ 端口在听
  curl_rc=0
  code="$(curl -sS --noproxy "" --max-time "$TIMEOUT_SEC" --socks5-hostname "127.0.0.1:${port}" -o /dev/null -w '%{http_code}' "$PROBE_URL" 2>/dev/null)" || { curl_rc=$?; code=000; }
  [[ -n "$code" ]] || code=000
  if (( curl_rc == 7 )); then
    port_state="NOT-LISTENING"
  else
    port_state="LISTENING"
  fi

  if is_healthy_code "$code"; then
    if [[ -f "$fail_file" ]]; then
      rm -f "$fail_file"
      log "RECOVERED ${unit} (socks5:${port} HTTP ${code}) 端口在听"
    fi
    continue
  fi

  prev="$(read_counter "$fail_file")"
  curr=$((prev + 1))
  write_counter "$fail_file" "$curr"
  if [[ "$port_state" == "LISTENING" ]]; then
    log "WARN ${unit} (socks5:${port} HTTP ${code}) 端口在听但探针失败 ⇒ 疑似半开 SSH 会话; consecutive_failures=${curr}/${TUNNEL_FAIL_THRESHOLD}"
  else
    log "WARN ${unit} (socks5:${port} HTTP ${code}) 端口未监听 ⇒ unit active 但服务没起; consecutive_failures=${curr}/${TUNNEL_FAIL_THRESHOLD}"
  fi

  # ── v4 决策: 四个条件同时满足才重启, 外加同一 unit 的冷却期 ──
  #   ① 站点出口可达(v4 新增): 出口不可达 ⇒ 重启必然失败 ⇒ 一律不动作。
  #     ⚠ 这一条是 2026-12-18 事故的直接止血点: 站点无出口时,
  #       旧判据会每 300s 重启一次三条永远连不上的隧道 = 重启风暴。
  reason=""
  age=""
  if [[ "$SITE_EGRESS_OK" != "1" ]]; then
    reason="站点出口不可达(${SITE_EGRESS_PROBE_URL} HTTP ${SITE_EGRESS_CODE}), 重启隧道不可能成功(SSH 连不到对端), 不动作"
  elif ! unit_is_active "$unit"; then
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
  # ⚠ 这里**不再**重启 wg-quick@wg-tsproxy.service。
  #   v2 原本用的是「is-active 为真就不重启 wg-quick」这条守卫, 但该 unit 是 oneshot 型,
  #   稳态就是 ActiveState=active + SubState=exited ⇒ is-active 永远为真 ⇒ 重启分支**从不执行**
  #   (一个一直存在但从未生效的守卫)。
  # ⚠ v3 起, WG 底层的修复**统一由上面的 WireGuard 会话停滞检测负责**(带连续轮次阈值
  #   与独立冷却期), 这里不再重复重启 WG:
  #   · 避免绕过「连续 WG_STALL_THRESHOLD 轮才动手」这条防抖纪律;
  #   · 避免与 systemd 的 Restart=always 叠成新的重启风暴(2026-12-08 的原始教训)。
  #   WG 修好之后, ts-proxy-tunnel-wg-hk.service 由 systemd 自己的 Restart=always 重连。
  systemctl restart "$unit" || logger -t ts-proxy-watchdog "ERR restart $unit rc=$?"
  record_restart "$restart_file" "$(date +%s)"
  rm -f "$fail_file"
done

# ── 端到端代理探测 ────────────────────────────────────────────────────────
# 经代理自身发一次真实 CONNECT 请求(走 SOCKS 上行 ⇒ 控制面), 覆盖"进程活着但
# 请求处理链路 stall"的故障面。上面的逐条 SOCKS 探测无法发现这一类。
# 代理的失败计数单独一个文件 => 与隧道的失败计数互不干扰。
proxy_code="$(curl -sS --max-time "${TIMEOUT_SEC}" \
  --proxy "${PROXY_PROBE_URL}" \
  --noproxy "" \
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
    # ⚠ 同上: 退役机走不到这里(脚本在「退役标记」段已 exit 0)。
    # v4: 出口不可达时重启代理也救不回出网能力(上游全断) ⇒ 不动作, 只报事实。
    if [[ "$SITE_EGRESS_OK" != "1" ]]; then
      log "WARN skip restart ts-controlplane-proxy.service: 站点出口不可达(${SITE_EGRESS_PROBE_URL} HTTP ${SITE_EGRESS_CODE}), 代理重启无法恢复出网能力, 不动作"
    else
      # 代理重启同样加冷却（防外部上游持续故障时每 2 分钟反复重启代理本身）：
      # 冷却内跳过但不重置失败计数，冷却期满后下一轮立即执行自愈。
      _now="$(date +%s)"
      _last="$(read_restart_epoch "$PROXY_RESTART_FILE" || echo 0)"
      _delta=$((_now - _last))
      if (( _delta < 0 )); then _delta=0; fi
      if [[ "$_last" == "0" ]] || (( _delta >= PROXY_MIN_RESTART_INTERVAL )); then
        log "HEAL restarting ts-controlplane-proxy.service after ${curr} consecutive e2e failures"
        systemctl restart ts-controlplane-proxy.service || logger -t ts-proxy-watchdog "ERR restart ts-controlplane-proxy rc=$?"
        record_restart "$PROXY_RESTART_FILE" "$_now"
        rm -f "$PROXY_FAIL_FILE"
      else
        log "WARN skip restart ts-controlplane-proxy.service: 距上次主动重启 ${_delta}s, 未满冷却期 ${PROXY_MIN_RESTART_INTERVAL}s"
      fi
    fi
  fi
fi
