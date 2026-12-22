#!/bin/bash
# net-01 侧：把 staging 的 Clash 配置 install 到 /etc/mihomo/ 并平滑重载（root 运行）
# 由 systemd timer 每分钟调用；只在 config.yaml 内容变化时重载，避免频繁重启。
set -euo pipefail

STAGE="/home/ops/.local/state/fleet-ops/clash-stage"
DEST="/etc/mihomo"
MARKER="$DEST/.last-applied-hash"
LOG="/var/log/net01-clash-apply.log"
FILES=(config.yaml geosite.dat geoip.dat country.mmdb)

log() { echo "$(date '+%F %T') $*" >> "$LOG"; }

[ -f "$STAGE/config.yaml" ] || { log "no staged config, skip"; exit 0; }

# 计算 staged config 的 hash，与已应用 hash 比对
NEWHASH="$(sha256sum "$STAGE/config.yaml" | awk '{print $1}')"
OLDHASH="$(cat "$MARKER" 2>/dev/null || echo '')"

if [ "$NEWHASH" = "$OLDHASH" ]; then
  log "unchanged ($NEWHASH), skip"
  exit 0
fi

log "=== apply start (new=$NEWHASH old=${OLDHASH:-none}) ==="
for f in "${FILES[@]}"; do
  [ -f "$STAGE/$f" ] || continue
  case "$f" in
    config.yaml) install -m 600 "$STAGE/$f" "$DEST/$f" ;;
    *) install -m 644 "$STAGE/$f" "$DEST/$f" ;;
  esac
  log "installed: $f"
done
echo "$NEWHASH" > "$MARKER"

# 强制监听 LAN IP（mihomo bind-address 在此版本不生效，靠 net01-lan-forward.py 补入口）
if ! grep -q '^mixed-port: 7890' "$DEST/config.yaml"; then
  sed -i '/^mixed-port:/d; /^bind-address:/d' "$DEST/config.yaml"
  sed -i '1i mixed-port: 7890\nbind-address: 192.168.77.237' "$DEST/config.yaml"
  log "re-wrote mixed-port/bind-address"
fi

systemctl restart land-proxy.service
log "land-proxy restarted, apply done"
