#!/bin/sh
# Tailscale 运行形态(只读)。
#
# 2026-12-05 unit-mac-04 的教训: App Store 版 tailscale 依赖图形登录会话 ——
# 机器重启后没人登录桌面, 守护进程就不起, tailnet 永远 offline, 而面板只会看到
# "down"; unit-mac-03 用 standalone tailscaled(LaunchDaemon, 常驻)所以没这个问题。
# ⇒ 把"跑的是哪种形态"变成可采集指标, 让"重启后会失联"在重启之前就能看见。
#
# 形态判据: 存在名为 tailscaled 的进程 ⇒ standalone(LaunchDaemon 常驻);
#           否则存在名为 Tailscale 的进程 ⇒ appstore(依赖 GUI 会话);
#           都没有 ⇒ none。
#
# ⚠ 本片段按字母序拼进同一段远端 sh —— 绝不能用退出语句(会把后面所有片段吞掉)。
#
# 输出: ts_running(0/1) / ts_mode(standalone|appstore|none) / ts_gui_only(0/1)
case "$(uname -s)" in
  Linux|Darwin)
    _ps=$(ps -Ao comm= 2>/dev/null | sed 's#.*/##')
    if printf '%s\n' "$_ps" | grep -qx 'tailscaled'; then
      _mode=standalone
    elif printf '%s\n' "$_ps" | grep -qx 'Tailscale'; then
      _mode=appstore
    else
      _mode=none
    fi
    _running=0
    [ "$_mode" != none ] && _running=1
    _gui=0
    [ "$_mode" = appstore ] && _gui=1
    echo "ts_running=$_running"
    echo "ts_mode=$_mode"
    echo "ts_gui_only=$_gui"
    ;;
esac
