#!/bin/sh
# MBP -> unit-mac-04 真 node_exporter SSH 回环隧道守护（127.0.0.1:19104 -> mac-04 127.0.0.1:19100，由 MBP crontab 每分钟兜底）
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
if lsof -nP -iTCP:19104 -sTCP:LISTEN >/dev/null 2>&1 || nc -z -w 1 127.0.0.1 19104 >/dev/null 2>&1; then
  exit 0
fi
mkdir -p "$HOME/.local/state/fleet-ops"
nohup /usr/bin/ssh -N -T -o BatchMode=yes -o IdentitiesOnly=no -o ExitOnForwardFailure=yes \
  -o ConnectTimeout=8 -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -o GatewayPorts=no \
  -L 127.0.0.1:19104:127.0.0.1:19100 xiamingxing@100.106.3.109 \
  >> "$HOME/.local/state/fleet-ops/mac04-nodeexp-tunnel.log" 2>&1 </dev/null &
sleep 6
if nc -z -w 2 127.0.0.1 19104 >/dev/null 2>&1; then
  echo "$(date -u +%FT%TZ) tunnel 19104 started"
  exit 0
fi
echo "$(date -u +%FT%TZ) tunnel 19104 FAILED to listen" >&2
exit 1
