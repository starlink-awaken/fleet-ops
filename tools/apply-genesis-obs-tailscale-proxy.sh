#!/usr/bin/env bash
# 固化 genesis-obs-01（PVE LXC 100 on 285h-01）的 tailscaled 控制面代理 drop-in。
#
# 背景：2026-12-15 观测栈迁入 LXC 100 后，容器内 tailscaled 直连控制面失败，
# 节点离线导致全部 genesis-* VIP 超时。注入代理后恢复。本脚本把该配置变为
# 可重复执行的部署步骤；重建 LXC 后重跑本脚本即可。
#
# 在 285h-01 上以 root 执行：
#   bash apply-genesis-obs-tailscale-proxy.sh [CTID]
set -euo pipefail

CTID="${1:-100}"
PROXY_URL="${PROXY_URL:-http://192.168.77.10:17890}"
DROPIN_DIR="/etc/systemd/system/tailscaled.service.d"
DROPIN_FILE="${DROPIN_DIR}/10-controlplane-proxy.conf"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "must run as root on the PVE host" >&2
  exit 1
fi

if ! pct status "$CTID" >/dev/null 2>&1; then
  echo "pct container $CTID not found" >&2
  exit 1
fi

tmp="$(mktemp)"
trap 'rm -f "$tmp"' EXIT

if pct exec "$CTID" -- test -f "$DROPIN_FILE" 2>/dev/null; then
  pct exec "$CTID" -- cat "$DROPIN_FILE" > "${tmp}.bak" 2>/dev/null || true
  if [[ -s "${tmp}.bak" ]]; then
    pct push "$CTID" "${tmp}.bak" "${DROPIN_FILE}.bak-$(date +%Y%m%d%H%M%S)" --perms 644
  fi
  rm -f "${tmp}.bak"
fi

pct exec "$CTID" -- mkdir -p "$DROPIN_DIR"
cat > "$tmp" <<EOF
[Service]
Environment="HTTP_PROXY=${PROXY_URL}"
Environment="HTTPS_PROXY=${PROXY_URL}"
Environment="NO_PROXY=localhost,127.0.0.1,::1,192.168.0.0/16,10.0.0.0/8,100.64.0.0/10,.local,.ts.net"
EOF
pct push "$CTID" "$tmp" "$DROPIN_FILE" --perms 644

pct exec "$CTID" -- systemctl daemon-reload
pct exec "$CTID" -- systemctl restart tailscaled

for _ in $(seq 1 20); do
  if pct exec "$CTID" -- tailscale status --json 2>/dev/null | python3 -c '
import json, sys
s = json.load(sys.stdin)
sys.exit(0 if s.get("BackendState") == "Running" else 1)
'; then
    echo "genesis-obs-01 (CT $CTID) tailscaled: Running"
    exit 0
  fi
  sleep 1
done

echo "tailscaled did not reach Running in time" >&2
exit 1
