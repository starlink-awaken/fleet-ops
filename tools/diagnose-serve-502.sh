#!/usr/bin/env bash
# 诊断: tailscaled serve 502 时, ReverseProxy 实际连向何处。
# 需要 sudo(重启 tailscaled + tcpdump 抓 lo0)。
#
# 用法: bash tools/diagnose-serve-502.sh

set -uo pipefail

echo "=== 重启 MBP tailscaled（加载 serve handler）==="
sudo launchctl kickstart -k system/com.tailscale.brew
sleep 6

TPID=$(pgrep -f "tailscaled --state" | head -1)
echo "  tailscaled PID=$TPID"

# 确认 8888 测试后端仍在
if ! curl --noproxy '*' -s --max-time 3 -o /dev/null http://127.0.0.1:8888/ 2>/dev/null; then
  (cd /tmp && /opt/homebrew/bin/python3 -m http.server 8888 --bind 127.0.0.1 >/tmp/probe8888.log 2>&1 &)
  sleep 2
fi
echo "  后端 8888 本地: $(curl --noproxy '*' -s --max-time 3 -o /dev/null -w '%{http_code}' http://127.0.0.1:8888/ 2>/dev/null)"

echo
echo "=== 后台抓包 lo0:8000 + lo0:8888 + 7890 ==="
sudo tcpdump -i lo0 -n -c 40 "tcp and (port 8000 or port 8888 or port 7890)" > /tmp/serve502.pcap.txt 2>&1 &
TCPDUMP_PID=$!
sleep 1

echo "=== 触发请求（第一次是真实的 502）==="
curl --noproxy '*' -s -i --max-time 10 http://mobile-mac-01.starling-lungfish.ts.net:8888/ 2>&1 | head -12 | sed 's/^/    /'

echo
echo "=== tailscaled 在该时刻的 TCP 连接 ==="
lsof -a -p "$TPID" -iTCP -nP 2>/dev/null | sed 's/^/    /' | tail -8

sleep 2
sudo kill "$TCPDUMP_PID" 2>/dev/null
echo
echo "=== tcpdump 抓到的连接 ==="
grep -E "Flags \[S\]|Flags \[S\.\]|\.7890|\.8000|\.8888" /tmp/serve502.pcap.txt 2>/dev/null | head -20 | sed 's/^/    /'
echo "  (看 tailscaled 的 SYN 目标是 127.0.0.1:8000/8888 还是 127.0.0.1:7890)"
