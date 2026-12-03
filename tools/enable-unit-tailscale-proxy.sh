#!/usr/bin/env bash
set -euo pipefail

# 幂等为 Linux 单位节点的 tailscaled 注入控制面专用 HTTP CONNECT 代理 drop-in：
# - 默认指向 exec-host-01 (192.168.77.10:17890)
# - 若本机即代理宿主，可传参 http://127.0.0.1:17890 并加 --local-proxy 声明 systemd 依赖
# - NO_PROXY 放行全部内网、100.64/10 CGNAT、*.ts.net 及三座自建 DERP 域

PROXY_URL="${1:-http://192.168.77.10:17890}"
LOCAL_PROXY="${2:-}"
DROPIN_DIR="/etc/systemd/system/tailscaled.service.d"
DROPIN_FILE="${DROPIN_DIR}/10-controlplane-proxy.conf"

if [[ "$(id -u)" -ne 0 ]]; then
  exec sudo -E bash "$0" "$@"
fi

mkdir -p "$DROPIN_DIR"

{
  if [[ "$LOCAL_PROXY" == "--local-proxy" ]]; then
    cat <<'EOF'
[Unit]
After=ts-controlplane-proxy.service
Wants=ts-controlplane-proxy.service

EOF
  fi
  cat <<EOF
[Service]
Environment="HTTP_PROXY=${PROXY_URL}"
Environment="HTTPS_PROXY=${PROXY_URL}"
Environment="NO_PROXY=localhost,127.0.0.1,::1,192.168.0.0/16,10.0.0.0/8,100.64.0.0/10,.local,.ts.net,derp.fshwjw.top,derp-bj.fshwjw.top,derp-bj2.fshwjw.top,120.48.23.127,derp-light.fshwjw.top"
EOF
} > "${DROPIN_FILE}.tmp"
chmod 644 "${DROPIN_FILE}.tmp"
mv "${DROPIN_FILE}.tmp" "$DROPIN_FILE"

systemctl daemon-reload
systemctl restart tailscaled

for _ in $(seq 1 15); do
  if ts_json="$(tailscale status --json 2>/dev/null)"; then
    if python3 - "$ts_json" <<'PY'
import json
import sys

s = json.loads(sys.argv[1])
online = bool(s.get("Self", {}).get("Online"))
health = s.get("Health") or []
print(f"Online={online} Relay={s.get('Self', {}).get('Relay')} Health={health}")
if not online or health:
    raise SystemExit(1)
PY
    then
      exit 0
    fi
  fi
  sleep 1
done

echo "ERROR: tailscaled 重启后未进入 Online=True 且 Health=[] 状态" >&2
tailscale status 2>&1 || true
exit 1
