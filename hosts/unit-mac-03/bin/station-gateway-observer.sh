#!/bin/sh
# station-gateway-observer.sh —— 站网关可达性观测(§0.31 第三层的**第一步: 只记不报**)
#
# 为什么要有它:
#   §0.31 的三层告警治理, 第三层是「站网关本身不可达」—— 它比第一层(域内多台失联)
#   更靠下一层: 站网关挂了 ⇒ ⇒ 整站失联 ⇒ ⇒ 第一层会先报 ⇒ ⇒ 第三层的价值不在于
#   「多报一次」, 而在于**区分「站断了」与「站里这一批机器坏了」**。
#
# ⚠ 为什么**先只观测、不告警**:
#   「站网关不可达」需要可靠判据, 而口径未定 —— ICMP 可能被禁, TCP 端口可能关,
#   两者都可能误判 ⇒ ⇒ 而这是**无人值守中枢** ⇒ ⇒ 判据选错 = 全站假 down ⇒ ⇒
#   与 §0.32 刚闭合的「launchd 假 down」教训同族 ⇒ ⇒ 不试错。
#   ⇒ ⇒ 所以第一步: **连续 24 小时只记录**, 统计两种口径的命中率与抖动, 之后再定判据。
#
# 它做什么:
#   每 5 分钟探一次站网关, 把**两种候选口径**的结果都记下来:
#     · ICMP(ping)
#     · TCP(443 / 80)
#   记录里**没有任何告警动作** —— 这个脚本不调用 notify, 不写 alerts.json。
#
# ⚠ 站网关地址的**真源**: 192.168.77.1
#   · tools/lab-egress-guard.sh 的 MAIN_GW
#   · tools/onboard-unit-linux.sh 的 GATEWAY 默认值
#   ⇒ ⇒ 不是「.1/.2 两个网关」—— 2026-12-10 实测: 192.168.77.2 是 **infer-01 的
#     第二块网卡地址**(en10), 它**不回 ICMP 但回 TCP/22** ⇒ ⇒ 若把它当网关,
#     「ICMP 不通」就是常态 ⇒ ⇒ 用它做判据必然误报。
#
# ⚠ fail-closed: 探针工具缺失或执行异常 ⇒ ⇒ 记 "unavailable"/"error",
#   **绝不记成 "ok"**(读不到 ≠ 正常)。
#
# ⚠ STATION_STATE_FILE: 演练(§0.49)要把样本写到**隔离**文件 ⇒ ⇒ 绝不能污染生产
#   样本流 ⇒ ⇒ 允许覆盖; 生产默认仍是 ~/.local/state/fleet-ops/station-gateway.jsonl。
#   ⚠ 同时 STATION_GATEWAY 可覆盖目标地址 ⇒ ⇒ 演练用**保留的不可达地址**做负对照,
#   **不碰**真实网关 ⇒ ⇒ 不会造成真告警、不会影响生产。
#
# 用法:
#   station-gateway-observer.sh            # 采一个样本并追加一行 JSON
#   station-gateway-observer.sh --state    # 只打印最后一次样本(不采集)
set -u

STATE_FILE="${STATION_STATE_FILE:-${HOME}/.local/state/fleet-ops/station-gateway.jsonl}"
STATE_DIR=$(dirname "$STATE_FILE")
GATEWAY="${STATION_GATEWAY:-192.168.77.1}"
MAX_LINES=2000
# 探针工具是**显式依赖**: 可用环境变量替换 ⇒ ⇒ 一是 fail-closed 的行为可被单测覆盖
# (把 STATION_PING 指向不存在的路径 ⇒ ⇒ 「工具缺失」这一态就能被测到, 而不是靠
# 改 PATH 把 mkdir/date 也一起藏掉), 二是现场换探针工具不用改脚本。
# ⚠ cron 的 PATH 很窄（不含 /sbin），而 macOS 的 ping 在 /sbin/ping
#   ⇒ 只写 `ping` 时 `command -v` 失败 ⇒ icmp 永远记 unavailable
#   （实测：手工跑 ping 成功，但采集样本里 icmp=unavailable 持续多日）。
#   ⇒ 优先用绝对路径；仍允许 STATION_PING 覆盖。
for _cand in /sbin/ping /usr/bin/ping /bin/ping; do
    [ -x "$_cand" ] && { _default_ping="$_cand"; break; }
done
PING_BIN="${STATION_PING:-${_default_ping:-ping}}"
for _cand in /usr/bin/nc /bin/nc /usr/local/bin/nc; do
    [ -x "$_cand" ] && { _default_nc="$_cand"; break; }
done
NC_BIN="${STATION_NC:-${_default_nc:-nc}}"

if [ "${1:-}" = "--state" ]; then
    [ -f "$STATE_FILE" ] || { echo "no-state"; exit 2; }
    tail -n 1 "$STATE_FILE"
    exit 0
fi

mkdir -p "$STATE_DIR" 2>/dev/null || { echo "state-dir-unavailable" >&2; exit 1; }

now_iso=$(date '+%Y-%m-%dT%H:%M:%S%z')

# ── 口径一: ICMP ──────────────────────────────────────────────────────────
icmp="unavailable"
icmp_ms=""
if command -v "$PING_BIN" >/dev/null 2>&1; then
    _out=$("$PING_BIN" -c 1 -W 1000 -t 2 "$GATEWAY" 2>&1)
    _rc=$?
    if [ "$_rc" -eq 0 ]; then
        icmp="ok"
        # macOS: round-trip min/avg/max/stddev = 0.894/0.894/0.894/0.000 ms
        # ⚠ 必须取 **avg 那一格**(第 2 段): 旧写法 `s/.*avg[^0-9]*\([0-9.]*\).*/\1/p` 里
        #   `[^0-9]*` 会把 "/max/stddev = " 整段吃掉 ⇒ ⇒ 抽到的是 **min**(实测 0.123 ≠ 0.200)。
        #   ⇒ ⇒ 当前 `-c 1` 时 min==avg ⇒ ⇒ **取值相同、不影响已采集样本**(可窗口中途修);
        #   ⇒ ⇒ 但一旦有人改成 `-c N` 就会系统性偏低 ⇒ ⇒ 取 avg 才是对的。
        # ⚠⚠⚥ 2026-12-10 15:45 生产实测踩过: `-c 1` 时 macOS 的 **stddev 槽位会打印 `nan`**
        #   (单样本 ⇒ 标准差无定义)⇒ ⇒ 形如 `0.829/0.829/0.829/nan ms`
        #   ⇒ ⇒ 旧写法要求**四个**分量全数字 ⇒ ⇒ 整行抽不出 ⇒ ⇒ `icmp_ms` 记成 null
        #   ⇒ ⇒ 实测 27 个样本里 **6 个**丢 RTT(22%)。
        #   ⇒ ⇒ 修法: 只解析 **前三个**分量(min/avg/max), 第四个整体忽略 ⇒ ⇒ nan 也不影响。
        #   ⇒ ⇒ 注意: 这只影响 RTT 分位(p50/p95), **不影响**判据(判据只看 ok/fail/unavailable)
        #   ⇒ ⇒ 但 §0.46「RTT 数值化」的口径必须在生产里真的兑现, 不能只在用例里兑现。
        _rtt_all=$(printf '%s\n' "$_out" | sed -n 's|.*=[[:space:]]*\([0-9.]*\)/\([0-9.]*\)/\([0-9.]*\)\(/[^[:space:]]*\)*[[:space:]].*|\1/\2/\3|p' | head -n 1)
        if [ -n "$_rtt_all" ]; then
            icmp_ms=$(printf '%s' "$_rtt_all" | cut -d/ -f2)
        fi
    else
        icmp="fail"
    fi
fi

# ── 口径二: TCP ───────────────────────────────────────────────────────────
probe_tcp() {
    # probe_tcp <port> ⇒ ⇒ "ok" / "fail" / "unavailable"
    _port=$1
    if ! command -v "$NC_BIN" >/dev/null 2>&1; then
        printf 'unavailable'
        return
    fi
    if "$NC_BIN" -G 2 -z "$GATEWAY" "$_port" >/dev/null 2>&1; then
        printf 'ok'
    else
        printf 'fail'
    fi
}

tcp443=$(probe_tcp 443)
tcp80=$(probe_tcp 80)

# ⚠ icmp_ms 必须是**数字**而不是字符串: 判据评估器要拿它算 p50/p95
#   ⇒ ⇒ 字符串会让统计静默变成空(实测踩过)⇒ ⇒ 这里校验并写成裸数字; 取不到 ⇒ ⇒ null。
# ⚠ 校验必须**严格**: "1." / "1.2.3" / "007" / ".5" 都不是合法 JSON 数字 ⇒ ⇒
#   写成裸数字会让**整行 JSON 解析失败** ⇒ ⇒ 该样本被静默丢弃(比写成字符串更糟)。
#   ⇒ ⇒ 只放行「整数」或「小数」且无前导零, 其余一律 null。
icmp_ms_json=$(printf '%s' "$icmp_ms" | awk '
    /^[0-9]+([.][0-9]+)?$/ {
        if ($0 !~ /^0[0-9]/) { print; exit }
    }
')
[ -n "$icmp_ms_json" ] || icmp_ms_json=null

sample=$(printf '{"ts":"%s","gateway":"%s","icmp":"%s","icmp_ms":%s,"tcp443":"%s","tcp80":"%s","alert":false}' \
    "$now_iso" "$GATEWAY" "$icmp" "$icmp_ms_json" "$tcp443" "$tcp80")

printf '%s\n' "$sample" >> "$STATE_FILE" 2>/dev/null || {
    echo "state-write-failed" >&2
    exit 1
}

# 轮转: 只留最近 MAX_LINES 行 ⇒ ⇒ 文件不无限增长(5 分钟一个样本 ⇒ 2000 行 ≈ 7 天)
_lines=$(wc -l < "$STATE_FILE" 2>/dev/null || echo 0)
if [ "$_lines" -gt "$MAX_LINES" ]; then
    _keep=$((MAX_LINES - 100))
    tail -n "$_keep" "$STATE_FILE" > "${STATE_FILE}.trim" 2>/dev/null &&
        mv "${STATE_FILE}.trim" "$STATE_FILE" 2>/dev/null
fi

printf '%s\n' "$sample"
exit 0
