#!/bin/sh
# Tailscale 运行形态(只读)。
#
# 2026-12-05 unit-mac-04 的教训: 只在图形登录会话里跑的 Tailscale ——
# 机器重启后没人登录桌面, 守护进程就不起, tailnet 永远 offline, 而面板只会看到
# "down"; unit-mac-03 用 standalone tailscaled(LaunchDaemon, 常驻)所以没这个问题。
# ⇒ 把"跑的是哪种形态"变成可采集指标, 让"重启后会失联"在重启之前就能看见。
#
# 取值只描述【我们检测到了什么】, 不判定装的是哪个商店包
# (评审 I-2: 旧取值 appstore 是在给"商店包"打包票 —— Tailscale 官方在 macOS 上的
#  两种 GUI 形态(App Store 的 IPNExtension 与 standalone .pkg 的 network extension)
#  都不叫 tailscaled, 官方原文"它们技术上并不是 tailscaled"):
#   daemon = 存在名为 tailscaled 的进程(开源守护进程形态, 系统级常驻, 不依赖图形登录)
#   app    = 存在 Tailscale 应用/扩展进程, 但【没有】tailscaled 守护进程
#   none   = 两者都没有
# ts_gui_only = 1 当且仅当 ts_mode=app(只有应用形态、没有守护进程)。
#
# 匹配的是**整行精确名**(grep -qx):
#   tailscaled                          ⇒ daemon
#   Tailscale                           ⇒ app(应用本体)
#   io.tailscale.ipn.macsys.network-extension ⇒ app(macOS 的 network extension;
#     真机 unit-mac-01 实测就是这个名字)
# ⚠ 刻意【不】匹配 IPNExtension —— 那是 macOS 上所有 network extension 宿主进程的
#   通用名(任何 VPN/NE 应用都在跑), 匹配它会把没装 Tailscale 的机器也判成 app。
#
# ⚠ 读不到就整段不输出: ps 不可用(没装 / 被拦掉 / PATH 被改写)⇒ 一行都不出,
#   面板显示"未采集"; 不能拿 none/0 冒充"确实没在跑"(仓规: 拿不到值就整行不输出)。
#   ps 可用但确实没有 tailscale 进程 ⇒ 那是**有效测量**, 照常输出 none/0/0。
#
# ⚠ 本片段按字母序拼进同一段远端 sh —— 绝不能用退出语句(会把后面所有片段吞掉)。
#
# 输出: ts_running(0/1) / ts_mode(daemon|app|none) / ts_gui_only(0/1)
case "$(uname -s)" in
  Linux|Darwin)
    _ps=$(ps -Ao comm= 2>/dev/null)
    _rc=$?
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
