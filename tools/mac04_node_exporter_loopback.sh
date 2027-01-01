#!/bin/sh
# mac-04 真 node_exporter（仅绑回环 127.0.0.1:19100，供 MBP SSH 隧道抓取；由用户 crontab 每分钟幂等守护）
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
if lsof -nP -iTCP:19100 -sTCP:LISTEN >/dev/null 2>&1 || nc -z -w 1 127.0.0.1 19100 >/dev/null 2>&1; then
  exit 0
fi
mkdir -p "$HOME/.local/log"
nohup "$HOME/.local/bin/node_exporter" --web.listen-address=127.0.0.1:19100 >> "$HOME/.local/log/node-exporter-19100.log" 2>&1 </dev/null &
sleep 2
if nc -z -w 2 127.0.0.1 19100 >/dev/null 2>&1; then
  echo "$(date -u +%FT%TZ) node_exporter 19100 started"
  exit 0
fi
echo "$(date -u +%FT%TZ) node_exporter 19100 FAILED to listen" >&2
exit 1
