#!/bin/sh
# Tailscale 运行形态(只读)。
#
# 2026-12-05 unit-mac-04 的教训: 只在图形登录会话里跑的 Tailscale ——
# 机器重启后没人登录桌面, 守护进程就不起, tailnet 永远 offline, 而面板只会看到
# "down"; unit-mac-03 有 tailscaled 守护进程(LaunchDaemon, 常驻)所以没这个问题。
# ⇒ 把"跑的是哪种形态"变成可采集指标, 让"重启后会失联"在重启之前就能看见。
#
# 取值只描述【我们检测到了什么】, 不替产品形态打包票:
#   daemon = 存在名为 tailscaled 的进程(open-source tailscaled, 以 root 常驻, 不依赖图形登录)
#   app    = 存在 Tailscale 用户态 App / 网络扩展进程, 但【没有】tailscaled 守护进程
#   none   = 两者都没有
# 仓内现场取证(docs/RUNBOOK-tailscale-direct-unit-mac-04.md §4.6, 2026-12-05 unit-mac-04 本机实测;
# 2026-12-05 unit-mac-01 实测同形): App Store 版 = 用户态 App + 网络扩展
# io.tailscale.ipn.macsys.network-extension, 机器上【没有】名为 tailscaled 的进程
# ⇒ 这种形态在本探针里只会读成 app, 达不到 daemon(要 daemon 只能装 open-source tailscaled)。
# ts_gui_only = 1 当且仅当 ts_mode=app(只有应用形态、没有守护进程)。
#
# 匹配的是**整行精确名**(grep -qx), 只认自家机器上实测见过的这几个名字:
#   tailscaled                          ⇒ daemon
#   Tailscale                           ⇒ app(用户态 App 本体)
#   io.tailscale.ipn.macsys.network-extension ⇒ app(网络扩展; App Store 版实测就是它)
# ⚠ 只匹配上面这些**自家机器上实测见过**的名字, 不去猜别的扩展进程名:
#   我们没见过它们, 贸然匹配可能把别的 NE/VPN 应用也当成 Tailscale
#   (假阳性 ⇒ 白名单机器上误报)。
#
# ⚠ 读不到就整段不输出: ps 不可用(没装 / 被拦掉 / PATH 被改写)⇒ 一行都不出,
#   面板显示"未采集"; 不能拿 none/0 冒充"确实没在跑"(仓规: 拿不到值就整行不输出)。
#   ps 可用但确实没有 tailscale 进程 ⇒ 那是**有效测量**, 照常输出 none/0/0。
#
# ⚠ ps 必须封顶(2026-12-05 最终评审 C-1): 被采集主机的进程表可能卡住(内核进程表
#   锁住、进程卡在不可中断睡眠)。探针片段按字母序拼进**同一段**远端 sh(整段只有
#   40s 共享预算)—— 一个卡死的片段会让整段脚本永远不返回, 采集器只好把**整台机器**
#   判成 down(活着的机器被报成宕机, 连续两轮后按 reach=crit 告警)。
#   ⇒ 照 probes.d/vol_usage.sh 的封顶范式: 后台起 ps + (sleep 5; kill -TERM) + wait;
#   超时(被 TERM 杀掉 ⇒ wait 返回 143)⇒ 走"读不到"分支 ⇒ 整段不输出。
#
# ⚠ 本片段按字母序拼进同一段远端 sh —— 绝不能用退出语句(会把后面所有片段吞掉)。
#
# 输出: ts_running(0/1) / ts_mode(daemon|app|none) / ts_gui_only(0/1)
case "$(uname -s)" in
  Linux|Darwin)
    # ⚠ 竞态修复(2026-12-16): 旧范式 ${TMPDIR}/.fleet-ts-$$ + 孤儿看门狗在 PID 复用时
    #   误杀后续进程 ⇒ 改 mktemp 唯一文件 + 看门狗校验文件仍在(完成已 rm ⇒ 不误杀)。
    # 封顶范式(照 probes.d/_template.sh): 后台起 ps + 看门狗 + wait。
    # ⚠ 外面套一层子 shell 并把它的 stderr 丢掉: 看门狗/作业通知随 shell 而异
    #   (bash / dash / POSIX sh 的作业通知行为各不相同, 具体会不会出现"Terminated: 15"
    #   取决于 shell 与竞态, 无法一概而论), 统一丢弃最省事 ——
    #   采集器把 stderr 当失败原因, 作业通知混进采集通道会被当成探针的诊断噪音。
    # ⚠ 子 shell 只用"成功/失败"表达结果(最后一条是 [ ... ]), 不用退出语句 ——
    #   片段按字母序拼进同一段远端 sh, 退出语句会吞掉后面所有片段。
    _pt=$(mktemp "${TMPDIR:-/tmp}/.fleet-ts.XXXXXX" 2>/dev/null)
    _rc=1
    if [ -n "$_pt" ] && [ -f "$_pt" ]; then
      if ! (
        ps -Ao comm= >"$_pt" 2>/dev/null &
        _pp=$!
        ( sleep 5; [ -f "$_pt" ] && kill -TERM "$_pp" 2>/dev/null ) >/dev/null 2>&1 &
        _pk=$!
        wait "$_pp" 2>/dev/null
        _prc=$?                  # ← 必须先抓住: 后面的 kill 会覆盖 $?
        kill -TERM "$_pk" 2>/dev/null
        [ "$_prc" = 0 ]
      ) 2>/dev/null; then
        _rc=1
      else
        _rc=0
      fi
    fi
    _ps=$(cat "$_pt" 2>/dev/null)
    rm -f "$_pt" 2>/dev/null
    _names=""
    if [ "$_rc" = 0 ]; then
      _names=$(printf '%s\n' "$_ps" | sed 's#.*/##')
      _rc=$?
    fi
    if [ "$_rc" = 0 ]; then
      if printf '%s\n' "$_names" | grep -qx 'tailscaled'; then
        _mode=daemon
      elif printf '%s\n' "$_names" | grep -qx 'Tailscale' ||
           printf '%s\n' "$_names" | grep -qx 'io.tailscale.ipn.macsys.network-extension'; then
        _mode=app
      else
        _mode=none
      fi
      _running=0
      [ "$_mode" != none ] && _running=1
      _gui=0
      [ "$_mode" = app ] && _gui=1
      echo "ts_running=$_running"
      echo "ts_mode=$_mode"
      echo "ts_gui_only=$_gui"
    fi
    ;;
esac
