#!/bin/sh
# LXC 容器回环 node_exporter SSH 隧道守护（MBP 本地回环 -> 远端 127.0.0.1:9100，由 MBP crontab 每分钟幂等守护）
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH

ensure_tunnel() {
  lp="$1"
  target="$2"
  if lsof -nP -iTCP:"$lp" -sTCP:LISTEN >/dev/null 2>&1 || nc -z -w 1 127.0.0.1 "$lp" >/dev/null 2>&1; then
    return 0
  fi
  mkdir -p "$HOME/.local/state/fleet-ops"
  nohup /usr/bin/ssh -N -T -o BatchMode=yes -o IdentitiesOnly=yes \
    -i "$HOME/.ssh/id_ed25519_um870" -o ExitOnForwardFailure=yes \
    -o ConnectTimeout=8 -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -o GatewayPorts=no \
    -L "127.0.0.1:${lp}:127.0.0.1:9100" "$target" \
    >> "$HOME/.local/state/fleet-ops/lxc-nodeexp-tunnels.log" 2>&1 </dev/null &
  sleep 6
  if nc -z -w 2 127.0.0.1 "$lp" >/dev/null 2>&1; then
    echo "$(date -u +%FT%TZ) tunnel ${lp} started -> $target"
    return 0
  fi
  echo "$(date -u +%FT%TZ) tunnel ${lp} FAILED to listen" >&2
  return 1
}

rc=0
ensure_tunnel 19105 "root@100.124.26.48" || rc=1
ensure_tunnel 19106 "root@100.120.125.119" || rc=1
exit "$rc"
