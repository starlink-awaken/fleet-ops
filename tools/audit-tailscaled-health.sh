#!/usr/bin/env bash
# 横向排查：各 macOS 节点的 tailscaled 控制面配置与连通性
# 目的：找出与 unit-mac-04 同类的隐患（tailscaled 拨不到控制面 ⇒ 被登出 ⇒ NoState）
#
# ⚠⚠⚥ 2026-12-11 判据订正（合并并发会话那批提交时复核发现）：
#   旧版把 DNS 解析到的 192.200.0.x 判成「假地址/错误段」⇒ **假阳性**：
#   Tailscale 控制面**就在** 192.200.0.0/16 —— 仓内台账 §0.17/§0.19 实证：
#     · asyncio.open_connection("controlplane.tailscale.com", 443) 实连 peer = 192.200.0.104
#     · getent hosts / dig @8.8.8.8 均给 192.200.0.107/113/114，当时判为「正确 A 记录 ⇒ DNS 未被污染」
#     · tailscaled 日志里的 192.200.0.102 / 192.200.0.109 都是它**拨控制面**的对端
#   ⇒ 落在这一段是**正常**；把它当假地址 = 每台健康机器都挂一个假 ⚠。
#
#   真隐患在 **IPv6**：unit-mac-04 的 tailscaled 日志是
#     `dial tcp [2606:b740:49::107]:443: connect: operation timed out`
#   ⇒ DNS 正常、A 记录正常，是 **IPv6 路径不可达** ⇒ tailscaled 优先拨 v6 控制面
#     ⇒ 拨不到 ⇒ 被登出 ⇒ BackendState=NoState。
#   ⇒ 故本脚本改为**分别实测 v4 / v6**，并据此给判读（不再给地址段贴标签）。
#
# 本脚本只读：不写任何文件、不改任何配置。
set -uo pipefail
TS=/opt/homebrew/bin/tailscale
SOCK=/var/run/tailscale.brew.sock
[ -S "$SOCK" ] || SOCK=/var/run/tailscaled.socket

echo "=== $(hostname -s) ==="
printf "  tailscaled socket : "; [ -S "$SOCK" ] && echo "$SOCK" || echo "缺失"
printf "  BackendState      : "; $TS --socket="$SOCK" status --json 2>/dev/null \
  | python3 -c 'import sys,json;print(json.load(sys.stdin).get("BackendState"))' 2>/dev/null || echo "?"
printf "  Health            : "; $TS --socket="$SOCK" status --json 2>/dev/null \
  | python3 -c 'import sys,json;h=json.load(sys.stdin).get("Health") or [];print(h[0][:80] if h else "(无告警)")' 2>/dev/null || echo "?"
printf "  plist 有代理       : "; plutil -p /Library/LaunchDaemons/*tailscale*.plist 2>/dev/null \
  | grep -ciE '"(HTTP_PROXY|HTTPS_PROXY)"' | tr -d '\n'; echo " 项"
printf "  DNS->controlplane : "; python3 -c '
import socket
try:
    infos = socket.getaddrinfo("controlplane.tailscale.com", 443)
    v4 = sorted({r[4][0] for r in infos if r[0] == socket.AF_INET})
    v6 = sorted({r[4][0] for r in infos if r[0] == socket.AF_INET6})
    # 控制面权威段 = 192.200.0.0/16（依据见文件头）⇒ 落在这一段是正常的，
    # 只有落到段外才值得看一眼；这里只报事实，不给控制面地址贴「假地址」标签。
    odd = [a for a in v4 if not a.startswith("192.200.")]
    print(("⚠ 异常段 " if odd else "OK ") + "v4=" + (",".join(v4[:2]) or "无") + " | v6=" + (",".join(v6[:1]) or "无"))
except Exception as e:
    print("解析失败", e)
' 2>/dev/null || echo "?"

# v4 / v6 分开实测：unit-mac-04 那类隐患的真判据是 IPv6 拨不通，不是 DNS 地址不对。
v4=$(curl -4 -s --max-time 8 -o /dev/null -w "%{http_code}" https://controlplane.tailscale.com/key 2>/dev/null) || v4="000"
v6=$(curl -6 -s --max-time 8 -o /dev/null -w "%{http_code}" https://controlplane.tailscale.com/key 2>/dev/null) || v6="000"
printf "  控制面 v4 直连     : %s\n" "$v4"
printf "  控制面 v6 直连     : %s\n" "$v6"
if [ "$v4" = "200" ] && [ "$v6" != "200" ]; then
  echo "  ⚠ 风险提示         : v4 通 / v6 不通 ⇒ tailscaled **若**优先拨 v6 控制面就会登出(NoState)(unit-mac-04 同类) ⇒ 是否真受影响看本机 BackendState/Health 两行(它们才是判据) ⇒ 建议配控制面代理或禁 IPv6"
elif [ "$v4" != "200" ]; then
  echo "  ⚠ 控制面不可达     : v4 也不通 ⇒ 直连拨不到控制面 ⇒ 必须走控制面代理"
else
  echo "  ✓ 控制面直连       : v4/v6 均通 ⇒ 直连路径正常"
fi
printf "  转发器(若有)       : "; launchctl print gui/$(id -u)/com.local.tailnet-forward 2>/dev/null \
  | grep -c "state = active" | awk '{if ($1>0) print "active"; else print "无"}'
