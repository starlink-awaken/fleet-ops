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
#   * ⚠ **任何可能阻塞在 I/O 上的外部命令(套接字 / 网络 / 挂载点 / 设备)必须封顶** ——
#     否则一个卡住的命令会拖死整段 40s 共享预算的远端脚本, 采集器只好把**整台机器**
#     判成 down(活着的机器被报成宕机, 连续两轮后按 reach=crit 告警)。
#       - 自带上界的命令天然满足这一条:
#           curl --max-time 4(intranet_reach.sh) / dig +time=3 +tries=1(dns_poison.sh)
#           / nc -w 2 与 timeout 2(derp_tcp.sh) / sudo -n(不会等密码, hw_sensors.sh)
#       - 纯本地、不会阻塞的调用(stat / id / awk 之类)不在此列; 但 $HOME 落在网络挂载
#         上的机器上, 连 stat 也可能卡住 —— 残余风险, 已知, 记录在案(见下面"已知残留")。
#     沿用 probes.d/vol_usage.sh 的 bg+kill 范式(2026-12-16 竞态修复后):
#         # ⚠ 临时文件必须 mktemp 唯一, 不能用 $$: 连续跑多个探针 / 同片段循环多次时
#         #   PID 会复用, 前一轮的孤儿看门狗(sleep N; kill) 3~5s 后醒来会误杀
#         #   【已复用该 PID 的】新一轮进程 ⇒ 输出缺失(实测测试偶发失败且随机游走)。
#         #   看门狗 kill 前必须校验临时文件仍在 —— 任务正常完成已 rm ⇒ 不误杀。
#         _vt=$(mktemp "${TMPDIR:-/tmp}/.fleet-xxx.XXXXXX" 2>/dev/null) || <读不到分支>
#         <命令> >"$_vt" 2>/dev/null &
#         _vp=$!
#         ( sleep 5; [ -f "$_vt" ] && kill -TERM "$_vp" 2>/dev/null ) >/dev/null 2>&1 &
#         _vk=$!
#         wait "$_vp" 2>/dev/null
#         _vrc=$?            # ← 必须先抓住: 后面的 kill 会覆盖 $?
#         kill -TERM "$_vk" 2>/dev/null
#         <用 $_vt 的值; 用完 rm -f "$_vt">
#     超时(被 TERM 杀掉 ⇒ wait 返回 143)⇒ 走"读不到"分支, **整段/整行不输出**,
#     绝不能拿 0 或 none 冒充"确实没有"。
#     ⚠ 需要区分"超时"与"命令真的失败"时: 143 = 超时(不输出), 其它非零 = 真失败
#       (可以输出 down 之类的结论)—— 实例见 probes.d/sec_status.sh 的
#       fail2ban-client ping(套接字调用, 服务端卡住时客户端会无限等)。
#   * ⚠ **累计预算**: 整段远端脚本只有 **40s 共享预算**(tools/collect.py 的 timeout=40),
#     所有片段的封顶**之和**必须留有余量; 单个封顶 **≤5s**, 片段总数 × 5s 明显
#     小于 40s 时才安全; 宁可把封顶调小(如 3s)也不要让总和逼近预算。
#     (现状: ts_health/host_mem/vol_usage 各 5s, host_mem 有两个目录 ⇒ 10s;
#      derp 3 端点 ×2s = 6s、dns 3s、intranet 4s、fail2ban 3s ⇒ 已经不宽裕,
#      每个外置卷再加 5s 的 df —— 新增封顶时优先取 3s 或更小。)
#   * 已知残留(不是缺陷, 记录在案):
#     - 孤儿 sleep: 封顶范式里那个 `( sleep N; kill -TERM … )` 在被测命令提前完成时
#       只杀掉看门狗子 shell, 其内部的 sleep 可能留下一个 PPID=1 的孤儿, 存活 ≤N 秒。
#       它不占采集通道的 fd ⇒ 无实际影响。
#     - TMPDIR 可写性: 封顶范式把输出落到 ${TMPDIR:-/tmp}/.fleet-xxx-$$; TMPDIR 不可写
#       (磁盘满/权限)⇒ 重定向失败 ⇒ 命令起不来 ⇒ 走"读不到"分支 ⇒ **整行不输出**
#       (不会输出错值), 但那一轮指标会静默缺失。
# 示例(把下面改成你的实现):
case "$(uname -s)" in
  Linux)   echo "example_metric=$(awk 'NR>2' /proc/net/dev | wc -l)";;
  Darwin)  echo "example_metric=$(sysctl -n hw.ncpu)";;
esac
