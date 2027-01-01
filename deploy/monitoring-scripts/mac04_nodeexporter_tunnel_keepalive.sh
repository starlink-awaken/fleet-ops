#!/bin/sh
# MBP -> unit-mac-04 真 node_exporter SSH 回环隧道守护（127.0.0.1:19104 -> mac-04 127.0.0.1:19100，由 MBP crontab 每分钟兜底）
# 超时后连组杀掉，不留孢子进程
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
# 核对监听者确为本隧道 ssh（防本地端口被其他进程占用造成假绿）；陌生占用不 kill 不起新 ssh，返回 1 报警日志
mkdir -p "$HOME/.local/state/fleet-ops"
LPID=$(lsof -nP -tiTCP:19104 -sTCP:LISTEN 2>/dev/null | head -n 1)
if [ -n "$LPID" ]; then
  LARGS=$(ps -p "$LPID" -o args= 2>/dev/null || true)
  case "$LARGS" in
    *ssh*"-L 127.0.0.1:19104:127.0.0.1:19100"*xiamingxing@100.106.3.109*) exit 0 ;;
    *ssh*xiamingxing@100.106.3.109*"-L 127.0.0.1:19104:127.0.0.1:19100"*) exit 0 ;;
    *)
      echo "$(date -u +%FT%TZ) port 19104 occupied by unexpected listener pid=$LPID ($LARGS), not touching it" >&2
      exit 1 ;;
  esac
fi
if nc -z -w 1 127.0.0.1 19104 >/dev/null 2>&1; then
  # lsof 看不到 PID 但端口可连：保守视为已在转发，不重复抢端口
  exit 0
fi
mkdir -p "$HOME/.local/state/fleet-ops"
nohup /usr/bin/ssh -N -T -o BatchMode=yes -o IdentitiesOnly=no -o ExitOnForwardFailure=yes \
  -o ConnectTimeout=8 -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -o GatewayPorts=no \
  -L 127.0.0.1:19104:127.0.0.1:19100 xiamingxing@100.106.3.109 \
  >> "$HOME/.local/state/fleet-ops/mac04-nodeexp-tunnel.log" 2>&1 </dev/null &
ssh_pid=$!
echo "$ssh_pid" > "$HOME/.local/state/fleet-ops/mac04-nodeexp-tunnel.pid"
sleep 6
if nc -z -w 2 127.0.0.1 19104 >/dev/null 2>&1; then
  echo "$(date -u +%FT%TZ) tunnel 19104 started (pid=$ssh_pid)"
  exit 0
fi
echo "$(date -u +%FT%TZ) tunnel 19104 FAILED to listen" >&2
# 超时后清理整个进程组
kill "$ssh_pid" 2>/dev/null || true
kill -TERM "-$ssh_pid" 2>/dev/null || true
exit 1
