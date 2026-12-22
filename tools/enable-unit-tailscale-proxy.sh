#!/usr/bin/env bash
set -euo pipefail

# 幂等为 Linux 单位节点的 tailscaled 注入控制面专用 HTTP CONNECT 代理 drop-in：
# - 默认指向 exec-host-01 (192.168.77.10:17890)
# - 若本机即代理宿主，可传参 http://127.0.0.1:17890 并加 --local-proxy 声明 systemd 依赖
# - NO_PROXY 放行全部内网、100.64/10 CGNAT、*.ts.net
#
# ⚠⚠⚥ 站点代理的**唯一 SSOT 是 exec-host-01(192.168.77.10:17890)** ⇒⇒ 不许再指向
#   unit-ops-01(192.168.77.31:17890): 那个实例已于 2026-12-10 退役 —— 它**没有任何上游**
#   (隧道 17891/17893 在那台机上不存在)⇒⇒ 是个**纯黑洞**(端口开着但一律 000),
#   而且是旧构建(白名单**拒绝公共 DERP**)⇒⇒ 站点机群有一半曾经指着它 ⇒⇒ 集体掉线。
#   背景与证据: hosts/unit-ops-01/README.md + 台账 §0.65 / §0.66。
# ⚠⚠⚥ NO_PROXY 里**不许**出现自建 DERP 端点(2026-12-10 实测, 台账 §0.61/§0.65):
#   站点 WAN 断 ⇒⇒ 直连必败 ⇒⇒ 写进 NO_PROXY 就是让 tailscaled **绕过**救援代理去直连
#   ⇒⇒ 站点退回公共 DERP ⇒⇒ 与对端不同中继 ⇒⇒ 数据面不通
#   ⇒⇒ 也就是把 §0.60 刚修好的「站点用回自己的中国中继」打回原形。
#   ⚠ 现场证据(2026-12-10 中枢侧): 在线节点 bot-02 的 drop-in 里**当时就带着**
#     derp.fshwjw.top / derp-bj2 / derp-bj / derp-light / 120.48.23.127
#     ⇒⇒ Linux 站点机这条坑**一直没修** ⇒⇒ 本脚本是第一次把 Linux 侧也改正。
#   ⇒ ⇒ NO_PROXY 覆盖**本地/局域网/tailnet 地址**、MagicDNS 域与控制面域名, DERP 一律走代理。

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
# Control-plane goes through the direct-first proxy (proven 2026-12-21):
# unit LAN NAT drops long-lived direct HTTPS connections after ~2min.
# The proxy tries direct first (0.5s), falls back to SOCKS if needed.
Environment="NO_PROXY=localhost,127.0.0.1,::1,192.168.0.0/16,10.0.0.0/8,100.64.0.0/10,.local,.ts.net"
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
