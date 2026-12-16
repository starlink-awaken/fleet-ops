#!/usr/bin/env bash
# 刷新 unit-mac-03 的 netmap（重启 tailscaled）。
#
# 背景：ACL 已加 `tag:hub -> 100.68.80.44:8000/1234/11434/18080/4000/9290`，
# 但 unit-mac-03 的 netmap 仍停在 10 条旧规则，导致它访问 MBP 模型服务时
# URLError（观察台因此把 4 项判 DOWN）。`debug force-netmap-update` 与
# `clear-netmap-cache` 均无效，必须重启 tailscaled 才会重新拉取 netmap。
#
# 需要 unit-mac-03 的 sudo。观察台/中枢服务由 cron 保活，重启后会自行恢复。
# 用法：bash tools/refresh-unit-mac-03-netmap.sh

set -uo pipefail

echo "=== 重启 unit-mac-03 tailscaled ==="
ssh -t unit-mac-03 'sudo launchctl kickstart -k system/com.tailscale.tailscaled' || true

echo
echo "（等待 tailscaled 重新上线后校验 netmap 规则数）"
for i in $(seq 1 12); do
  sleep 5
  n=$(ssh -o BatchMode=yes -o ConnectTimeout=8 unit-mac-03 \
        '/opt/homebrew/bin/tailscale --socket=/var/run/tailscale.brew.sock debug netmap 2>/dev/null | grep -c PacketFilter' 2>/dev/null || echo "")
  rules=$(ssh -o BatchMode=yes -o ConnectTimeout=8 unit-mac-03 \
        '/opt/homebrew/bin/tailscale --socket=/var/run/tailscale.brew.sock debug netmap 2>/dev/null' 2>/dev/null \
        | python3 -c "import sys,json;d=json.load(sys.stdin);print(len(d.get('PacketFilter') or []))" 2>/dev/null || echo "?")
  echo "  第 ${i} 次: netmap 规则数 = ${rules}"
  if [ "${rules}" != "?" ] && [ "${rules}" -gt 10 ] 2>/dev/null; then
    echo "  ✓ netmap 已刷新（>10 条）"
    break
  fi
done

echo
echo "=== 验证 unit-mac-03 -> MBP 模型服务 ==="
ssh -o BatchMode=yes -o ConnectTimeout=10 unit-mac-03 '
  for p in 8000 1234 11434 18080; do
    printf "  100.68.80.44:%-6s -> " "$p"
    curl -s --max-time 8 -o /dev/null -w "%{http_code}\n" "http://100.68.80.44:$p/v1/models" 2>/dev/null
  done' || true

echo
echo "若仍不通: 说明 ACL 的 dst=100.68.80.44 规则未在 unit-mac-03 侧展开，"
echo "          可改用 tag:hub -> autogroup:member 的全端口规则，或把 MBP 打上 tag:inference。"
