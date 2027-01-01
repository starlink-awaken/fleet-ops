#!/bin/sh
# LXC obs-01 回环 127.0.0.1:19091 -> MBP 主 Prometheus 127.0.0.1:9091 反向 SSH 隧道守护（供 LXC Grafana Prometheus-Fleet 数据源消费）
# 端到端校验远端回环端口可连，避免本地 ssh 假活导致 LXC 侧隧道失效。
# 超时后连组杀掉，不留孢子进程
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
if /usr/bin/ssh -F /dev/null -o BatchMode=yes -o ConnectTimeout=5 root@100.108.26.53 'nc -z -w 2 127.0.0.1 19091' >/dev/null 2>&1; then
  exit 0
fi
for p in $(pgrep -f 'R 127.0.0.1:19091:127.0.0.1:9091' 2>/dev/null); do
  kill "$p" 2>/dev/null || true
done
sleep 1
mkdir -p "$HOME/.local/state/fleet-ops"
nohup /usr/bin/ssh -N -T -F /dev/null -o BatchMode=yes -o ExitOnForwardFailure=yes \
  -o ConnectTimeout=8 -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -o GatewayPorts=no \
  -R 127.0.0.1:19091:127.0.0.1:9091 root@100.108.26.53 \
  >> "$HOME/.local/state/fleet-ops/obs-lxc-prom-forward.log" 2>&1 </dev/null &
ssh_pid=$!
echo "$ssh_pid" > "$HOME/.local/state/fleet-ops/obs-lxc-prom-forward.pid"
sleep 6
if /usr/bin/ssh -F /dev/null -o BatchMode=yes -o ConnectTimeout=5 root@100.108.26.53 'nc -z -w 2 127.0.0.1 19091' >/dev/null 2>&1; then
  echo "$(date -u +%FT%TZ) reverse tunnel LXC:19091 -> MBP:9091 started (pid=$ssh_pid)"
  exit 0
fi
echo "$(date -u +%FT%TZ) reverse tunnel LXC:19091 FAILED" >&2
# 超时后清理整个进程组
kill "$ssh_pid" 2>/dev/null || true
kill -TERM "-$ssh_pid" 2>/dev/null || true
exit 1
