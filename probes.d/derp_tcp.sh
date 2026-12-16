#!/bin/sh
# DERP 中继 TCP 拨测(2026-11-05 unit 端口漂移事故后加): STUN 活着不等于中继可用, 必须探数据面端口。
# 只测 TCP 8443 连通 —— 单位网/跨境中间盒会 RST openssl/curl 类 TLS 握手但放行 tailscaled(Go TLS),
# TLS 层在此不可靠; 证书链校验由 hub 侧 ~/bin/derp-probe.sh (python ssl) 分层负责。
# 输出故障计数: 0=健康 1=故障(与 thresholds "越大越糟" 语义一致)。
# 降级链: nc(openbsd 系, macOS/多数 Linux) → timeout+bash /dev/tcp(bot 集群无 nc); 任一通即健康。
#
# ⚠⚠ 2026-12-10 订正(实测, 站点无 WAN 时暴露): 原来这里用 `nc -z -w 2 <域名> 8443` 以为封顶 2s
#   ⇒ ⇒ **在 macOS 上不成立**。实测(中枢 unit-mac-03):
#     `time nc -z -w 2 derp.fshwjw.top 8443` = **1 分 15.09 秒**
#   ⇒ macOS 自带 nc 的 -w 不约束 connect(更不约束它前面那次 DNS 解析)⇒ ⇒ 等满内核 TCP 超时。
#   ⇒ ⇒ 后果不是"探针慢", 是**整台活着的机器被采集器判成 down**:
#     中枢自己的 state.json 里 unit-mac-03 = down/local:超时(它根本没走 SSH, 是本地探针被拖死),
#     studio-ts / unit-studio / unit-mac-04 同款 ⇒ ⇒ 一次"站点没 WAN"造出 4 台假宕机。
#   ⇒ ⇒ 现在改用 probes.d/_template.sh 规定的 **bg+kill 封顶范式**: 整个探测(含 DNS 解析)封顶 2s,
#     被 TERM 杀掉 ⇒ 与"连不上"同义(不可达)⇒ ⇒ 绝不拖死 40s 共享预算。
#   ⇒ 共享预算核算: 2 端点 × 2s = 4s(无 nc 的机器走 bash/timeout 路径, 同样 2s/端点)。
#
# ⚠ 2026-12-10 追加: 本机**没有直连出口**时(单位站点走救援代理, egress=0)⇒ ⇒ 直连 DERP 拨测
#   **没有意义**(tailscaled 实际是经代理到 DERP 的, 尾网照常工作)⇒ ⇒ 此时整段**不输出** derp_* 指标。
#   为什么必须这样: 不输出 ⇒ 不产生"在役中继断了"的假告警(该键 warn/crit 同为 0.5, 全站适用,
#   一旦全站 egress=0 ⇒ 告警风暴); 输出 1 ⇒ 把"代理模式"误报成"中继故障"⇒ ⇒ 指标本身是假的。
#   FLEET_EGRESS 由 tools/collect.py 的 PROBE 段导出(=1 有直连出口 / =0 没有); 缺省按 1 处理。
#
# 已知边界豁免(2026-11-05 实测): 下列机器到 DERP 的 8443 真实不可达, 属机器自身网络
# 受限而非 DERP 故障, 不输出指标以免常态告警:
#   bot-05     — 单位实验网受限(其余 bot 正常, 个案待查)
#   proud-bird-1 (bwg2) — 被墙 VPS, 跨境出站受限(ssh 需 v6/跳板)
# 注意: 本片段与 sec_status.sh 拼在同一段远端 sh 里执行(collect.py 按字母序拼接),
#       绝不能用 exit —— 会吞掉后续片段(曾致豁免机的 f2b/暴破/pwauth 指标静默消失)。
case "$(hostname -s 2>/dev/null)" in
  bot-05|proud-bird-1) SKIP_DERP=1 ;;
esac
# 没有直连出口 ⇒ 直连 DERP 拨测不成立 ⇒ 不输出指标(不是 0, 也不是 1, 是"这条测法在本机不适用")
[ "${FLEET_EGRESS:-1}" = "0" ] && SKIP_DERP=1
if [ -z "$SKIP_DERP" ]; then
probe() { # $1=hostname; 整个探测(含 DNS 解析)封顶 2s —— bg+kill 范式, 不依赖 nc 的 -w 是否真的生效
  _rc=1
  if command -v nc >/dev/null 2>&1; then
    ( nc -z "$1" 8443 >/dev/null 2>&1 ) &
    _dp=$!
    ( sleep 2; kill -TERM "$_dp" 2>/dev/null ) >/dev/null 2>&1 &
    _dk=$!
    wait "$_dp" 2>/dev/null
    _drc=$?              # ← 必须先抓住: 后面的 kill 会覆盖 $?
    kill -TERM "$_dk" 2>/dev/null
    [ "$_drc" -eq 0 ] && _rc=0
  elif command -v bash >/dev/null 2>&1 && command -v timeout >/dev/null 2>&1; then
    timeout 2 bash -c "exec 3<>/dev/tcp/$1/8443" 2>/dev/null && _rc=0
  fi
  echo "$_rc"
}
echo "derp_bj_fail=$(probe derp-bj2.fshwjw.top)"	# 2026-12-09 订正: 901 已切到 derp.fshwjw.top ⇒ 本条不再是"北京在役中继", 改盯**倒备** bd-bj/derp-bj2 的可用性(它还在跑, 实测 8443 OPEN); 旧 derp-bj/bj-aly 已停, derp-light 随 light 退役删
echo "derp_sh_fail=$(probe derp.fshwjw.top)"	# 2026-12-09 订正: derp.fshwjw.top 现在**同时**承载 region 900 与 901 ⇒ 这一条才是"在役 DERP 中继"的哨兵
fi
