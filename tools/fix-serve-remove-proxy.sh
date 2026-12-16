#!/usr/bin/env bash
# 修复: 移除 MBP tailscaled plist 的 HTTP_PROXY/HTTPS_PROXY。
#
# 依据: unit-mac-03 的 serve 正常, 其代理是 LAN 地址(192.168.77.10:17890);
#       MBP 的代理是 127.0.0.1:7890(Clash)。Go 的 httpproxy 理应绕过 loopback 目标,
#       但若 tailscaled 的 ReverseProxy 用了自定义 Transport, 就会把 serve 请求
#       也塞进 Clash, 而 Clash 对本地端口转发失败 ⇒ 502。
#       实测所有本地服务(含纯 http.server 8888)经 serve 全部 502, 指向"出站被代理劫持"。
#
# 需要 sudo。 影响: MBP tailnet 断约 5-10 秒。
# 用法: bash tools/fix-serve-remove-proxy.sh
# 回滚: 恢复备份 plist 后重启。

set -uo pipefail

PLIST="/Library/LaunchDaemons/com.tailscale.brew.plist"
BAK="${PLIST}.bak-serve-proxy-$(date +%Y%m%d-%H%M%S)"

echo "=== 1) 备份 plist ==="
sudo cp "$PLIST" "$BAK" && echo "  -> $BAK"

echo
echo "=== 2) 移除 HTTP_PROXY / HTTPS_PROXY（保留 no_proxy）==="
sudo /usr/libexec/PlistBuddy -c "Delete :EnvironmentVariables:HTTP_PROXY"  "$PLIST" 2>/dev/null && echo "  删除 HTTP_PROXY"
sudo /usr/libexec/PlistBuddy -c "Delete :EnvironmentVariables:HTTPS_PROXY" "$PLIST" 2>/dev/null && echo "  删除 HTTPS_PROXY"
sudo /usr/libexec/PlistBuddy -c "Delete :EnvironmentVariables:http_proxy"  "$PLIST" 2>/dev/null && echo "  删除 http_proxy"
sudo /usr/libexec/PlistBuddy -c "Delete :EnvironmentVariables:https_proxy" "$PLIST" 2>/dev/null && echo "  删除 https_proxy"
echo "  当前 EnvironmentVariables:"
sudo /usr/libexec/PlistBuddy -c "Print :EnvironmentVariables" "$PLIST" 2>/dev/null | sed 's/^/    /'

echo
echo "=== 3) 重新 bootstrap（plist 是 buffered）==="
sudo launchctl bootout system "$PLIST" 2>/dev/null
sleep 1
sudo launchctl bootstrap system "$PLIST"
sleep 8
echo "  tailscaled: $(pgrep -f 'tailscaled --state' | head -1)"
echo "  版本: $(/opt/homebrew/bin/tailscale version 2>/dev/null | head -1)"

echo
echo "=== 4) 验证 serve（第一次请求是真实结果）==="
for u in "http://mobile-mac-01.starling-lungfish.ts.net:8888/" \
         "http://mobile-mac-01.starling-lungfish.ts.net:8000/v1/models" \
         "http://mobile-mac-01.starling-lungfish.ts.net:11434/api/tags" \
         "http://mobile-mac-01.starling-lungfish.ts.net:1234/v1/models" \
         "http://mobile-mac-01.starling-lungfish.ts.net:18080/v1/models"; do
  printf '  %-56s ' "$u"
  curl --noproxy '*' -s --max-time 10 -o /dev/null -w '%{http_code}\n' "$u" 2>/dev/null
done

echo
echo "若仍 502: 说明不是代理, 用 bash tools/diagnose-serve-502.sh 抓包定位。"
echo "若 200: 修复成功。回滚方式: sudo cp $BAK $PLIST && sudo launchctl bootout system $PLIST && sudo launchctl bootstrap system $PLIST"
