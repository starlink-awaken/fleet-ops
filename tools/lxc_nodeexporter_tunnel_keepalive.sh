#!/bin/sh
# 回环 node_exporter SSH 隧道守护（LXC 容器与 VPS 的远端 127.0.0.1:9100 -> MBP 本地回环；由 MBP crontab 每分钟幂等守护）
# 每条隧道独立守护：失败时不阻塞后续隧道；超时后连组杀掉，不留孢子进程
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH

ensure_tunnel() {
  lp="$1"
  target="$2"
  keyf="$3"
  # 正常：已经在听，不重复启动
  if nc -z -w 1 127.0.0.1 "$lp" >/dev/null 2>&1; then
    return 0
  fi
  # 被其他进程占用：不抢，返回 1（报警日志由调用方决定）
  lpid=$(lsof -nP -tiTCP:"$lp" -sTCP:LISTEN 2>/dev/null | head -n 1)
  if [ -n "$lpid" ]; then
    largs=$(ps -p "$lpid" -o args= 2>/dev/null || true)
    case "$largs" in
      *ssh*"127.0.0.1:${lp}:127.0.0.1:9100"*"$target"*) return 0 ;;
      *ssh*"$target"*"127.0.0.1:${lp}:127.0.0.1:9100"*) return 0 ;;
      *)
        echo "$(date -u +%FT%TZ) port ${lp} occupied by unexpected listener pid=$lpid, not touching it" >&2
        return 1 ;;
    esac
  fi
  mkdir -p "$HOME/.local/state/fleet-ops"
  nohup /usr/bin/ssh -N -T -o BatchMode=yes -o IdentitiesOnly=yes \
    -i "$keyf" -o ExitOnForwardFailure=yes \
    -o ConnectTimeout=8 -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -o GatewayPorts=no \
    -L "127.0.0.1:${lp}:127.0.0.1:9100" "$target" \
    >> "$HOME/.local/state/fleet-ops/lxc-nodeexp-tunnels.log" 2>&1 </dev/null &
  ssh_pid=$!
  echo "$ssh_pid" > "$HOME/.local/state/fleet-ops/lxc-tunnel-${lp}.pid"
  sleep 6
  if nc -z -w 2 127.0.0.1 "$lp" >/dev/null 2>&1; then
    echo "$(date -u +%FT%TZ) tunnel ${lp} started -> $target (pid=$ssh_pid)"
    return 0
  fi
  echo "$(date -u +%FT%TZ) tunnel ${lp} FAILED to listen" >&2
  # 超时后清理整个进程组
  kill "$ssh_pid" 2>/dev/null || true
  kill -TERM "-$ssh_pid" 2>/dev/null || true
  return 1
}

rc=0
ensure_tunnel 19105 "root@100.124.26.48" "$HOME/.ssh/id_ed25519_um870" || rc=1
ensure_tunnel 19106 "root@100.120.125.119" "$HOME/.ssh/id_ed25519_um870" || rc=1
ensure_tunnel 19107 "root@100.74.71.119" "$HOME/.ssh/id_ed25519" || rc=1
ensure_tunnel 19108 "root@100.102.71.17" "$HOME/.ssh/id_ed25519" || rc=1
ensure_tunnel 19109 "root@100.84.129.26" "$HOME/.ssh/id_ed25519" || rc=1
ensure_tunnel 19110 "root@100.105.22.93" "$HOME/.ssh/id_ed25519" || rc=1
ensure_tunnel 19111 "root@100.72.90.8" "$HOME/.ssh/id_ed25519" || rc=1
exit "$rc"
