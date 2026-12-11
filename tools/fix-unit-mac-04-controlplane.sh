#!/usr/bin/env bash
# 修复 unit-mac-04 的 tailscaled 控制面连不通（NoState / logged out）
#
# 根因（2026-12-11 实测）：
#   tailscaled Health 报 "You are logged out. fetch control key: ...
#   dial tcp [2606:b740:49::107]:443: connect: operation timed out"
#   ⇒ 是 **IPv6 到控制面不可达**（无 IPv6 路由 / 被墙），tailscaled 优先拨 v6
#     ⇒ 拨不到控制面 ⇒ 被登出 ⇒ BackendState=NoState。
#   ⚠⚠⚥ 订正（2026-12-11 复核时发现）：本机 DNS 解析 controlplane.tailscale.com
#     到 192.200.0.x 是**正确**的 —— Tailscale 控制面就在 192.200.0.0/16
#     （实连 peer = 192.200.0.104；getent/dig @8.8.8.8 给 192.200.0.107/113/114，
#     当时被判「正确 A 记录 ⇒ DNS 未被污染」）。把它当成「DNS 指向错误地址」是
#     判据写错了 —— 真因是 IPv6 路径不通。
#   代理 192.168.77.10:17890 实测：TCP OPEN，经它访问 controlplane 返回 200
#   （代理走 IPv4 上行 ⇒ 绕开不可达的 IPv6）。
#   对照：unit-mac-03 的 plist 配了 192.168.77.10:17890 控制面代理，故正常。
#
# 本脚本做的事（全部可回滚）：
#   1. 备份 plist
#   2. 写入与 unit-mac-03 相同的代理环境变量（含 no_proxy 排除 tailnet 网段）
#   3. 重启 tailscaled
#   4. 报告 BackendState / Health / AuthURL
#
# 用法：sudo bash fix-unit-mac-04-controlplane.sh
# 回滚：把备份 plist 拷回并重启（脚本末尾会打印备份路径）

set -uo pipefail

PLIST="/Library/LaunchDaemons/com.tailscale.tailscaled.plist"
PROXY="http://192.168.77.10:17890"
NOPROXY="localhost,127.0.0.1,::1,192.168.77.0/24,100.64.0.0/10,.local,.ts.net"
TS="/opt/homebrew/bin/tailscale"
SOCK="/var/run/tailscale.brew.sock"

if [ "$(id -u)" -ne 0 ]; then
  echo "需要 root：sudo bash $0" >&2
  exit 1
fi
if [ ! -f "$PLIST" ]; then
  echo "找不到 $PLIST" >&2
  exit 1
fi

BAK="${PLIST}.bak-controlplane-$(date +%Y%m%d-%H%M%S)"
cp "$PLIST" "$BAK" && echo "[1/4] 已备份 -> $BAK"

echo "[2/4] 写入代理环境变量"
/usr/libexec/PlistBuddy -c "Delete :EnvironmentVariables" "$PLIST" 2>/dev/null
/usr/libexec/PlistBuddy -c "Add :EnvironmentVariables dict" "$PLIST" 2>/dev/null
for k in all_proxy ALL_PROXY http_proxy HTTP_PROXY https_proxy HTTPS_PROXY; do
  /usr/libexec/PlistBuddy -c "Add :EnvironmentVariables:$k string $PROXY" "$PLIST" 2>/dev/null
done
/usr/libexec/PlistBuddy -c "Add :EnvironmentVariables:no_proxy string $NOPROXY" "$PLIST" 2>/dev/null
/usr/libexec/PlistBuddy -c "Add :EnvironmentVariables:NO_PROXY string $NOPROXY" "$PLIST" 2>/dev/null
/usr/libexec/PlistBuddy -c "Print :EnvironmentVariables" "$PLIST" | sed 's/^/    /'

echo "[3/4] state 文件检查"
ls -la /var/lib/tailscale/ 2>/dev/null | sed 's/^/    /' || echo "    （目录不可读）"

echo "[4/4] 重启 tailscaled"
launchctl bootout system "$PLIST" 2>/dev/null
sleep 1
launchctl bootstrap system "$PLIST"
sleep 10

echo
echo "=== 结果 ==="
"$TS" --socket="$SOCK" status 2>&1 | head -6
echo "--- json 摘要 ---"
"$TS" --socket="$SOCK" status --json 2>/dev/null | /opt/homebrew/bin/python3 -c '
import sys,json
d=json.load(sys.stdin)
print("  BackendState:", d.get("BackendState"))
h=d.get("Health") or []
print("  Health:", h[:2] if h else "(无告警)")
print("  AuthURL:", d.get("AuthURL") or "(无)")
s=d.get("Self") or {}
print("  Self.Online:", s.get("Online"), "| IPs:", s.get("TailscaleIPs"))
' 2>/dev/null

echo
echo "判读："
echo "  BackendState=Running 且 Online=True  → 已恢复，无需进一步操作"
echo "  BackendState=NeedsLogin 且 有 AuthURL → 浏览器打开 AuthURL 授权即可（不需要 API key）"
echo "  Health 仍报 controlplane 超时      → 代理本身不通，检查 192.168.77.10:17890"
echo
echo "回滚：sudo cp $BAK $PLIST && sudo launchctl bootout system $PLIST && sudo launchctl bootstrap system $PLIST"
