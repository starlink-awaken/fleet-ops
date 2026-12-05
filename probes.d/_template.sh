#!/bin/sh
# 新指标采集片段模板 —— 复制本文件改名, 填实现, 并在 config/metrics.toml 注册。
# 约定:
#   * 只输出 key=value 行(与 PROBE 同协议), 只读, 全程 POSIX sh
#   * 分平台自行判断: case "$(uname -s)" in Linux) ... ;; Darwin) ... ;; esac
#   * 拿不到值就整行不输出(如 macOS 温度), parse 侧自动缺省
#   * 文件名即语义: tcp_conn.sh 输出 tcp_conn=123
#   * ⚠ 绝不能用 exit —— 片段按字母序拼进同一段远端 sh(collect.py 把 probes.d/*.sh
#     拼在 PROBE 后面一次推过去), exit 会吞掉后面所有片段。
#     (probes.d/derp_tcp.sh 与 dns_poison.sh 都踩过这条: macOS 上 exit 0 提前退出,
#      导致 intranet_reach.sh / sec_status.sh 的指标静默消失。)
#   * ⚠ **每个本地片段调用的外部命令都必须封顶** —— 否则一个卡住的命令会拖死整段
#     40s 共享预算的远端脚本, 采集器只好把**整台机器**判成 down(活着的机器被报成宕机,
#     连续两轮后按 reach=crit 告警)。沿用 probes.d/vol_usage.sh 的 bg+kill 范式:
#         _vt="${TMPDIR:-/tmp}/.fleet-xxx-$$"
#         <命令> >"$_vt" 2>/dev/null &
#         _vp=$!
#         ( sleep 5; kill -TERM "$_vp" 2>/dev/null ) >/dev/null 2>&1 &
#         _vk=$!
#         wait "$_vp" 2>/dev/null
#         _vrc=$?            # ← 必须先抓住: 后面的 kill 会覆盖 $?
#         kill -TERM "$_vk" 2>/dev/null
#     超时(被 TERM 杀掉 ⇒ wait 返回 143)⇒ 走"读不到"分支, **整段/整行不输出**,
#     绝不能拿 0 或 none 冒充"确实没有"。
# 示例(把下面改成你的实现):
case "$(uname -s)" in
  Linux)   echo "example_metric=$(awk 'NR>2' /proc/net/dev | wc -l)";;
  Darwin)  echo "example_metric=$(sysctl -n hw.ncpu)";;
esac
