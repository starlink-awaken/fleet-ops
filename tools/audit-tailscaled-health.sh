#!/usr/bin/env bash
# 横向排查：各 macOS 节点的 tailscaled 控制面配置与连通性
# 目的：找出与 unit-mac-04 同类的隐患（缺代理 + DNS 指向错误地址）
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
    addrs=sorted({r[4][0] for r in socket.getaddrinfo("controlplane.tailscale.com",443)})
    bad=[a for a in addrs if a.startswith("192.200.")]
    print(("⚠ fake/错误段 " if bad else "OK ")+str(addrs[:2]))
except Exception as e:
    print("解析失败", e)
' 2>/dev/null || echo "?"
printf "  直连控制面         : "; curl -s --max-time 8 -o /dev/null -w "%{http_code}\n" \
  https://controlplane.tailscale.com/key 2>/dev/null || echo FAIL
printf "  转发器(若有)       : "; launchctl print gui/$(id -u)/com.local.tailnet-forward 2>/dev/null \
  | grep -c "state = active" | sed 's/^1$/active/;s/^0$/无/'
