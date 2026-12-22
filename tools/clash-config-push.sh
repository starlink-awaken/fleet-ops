#!/bin/bash
# MBP → net-01 订阅配置分发（P0）
# 把 ClashX Meta 当前生效配置 + geodata 推到 net-01 的 staging 目录。
# net-01 侧由 systemd timer 负责 install 到 /etc/mihomo/ 并重载 mihomo。
#
# 凭据边界：本脚本只 scp 配置/数据文件，内容由属主管理；不读取订阅 URL、不写仓库。
# 调用：MBP crontab 每天 03:10 / 15:10 执行（config.yaml 由 ClashX Meta 03:00 更新）。
set -euo pipefail

SRC_DIR="$HOME/.config/clash.meta"
STAGE="ops@192.168.77.237:/home/ops/.local/state/fleet-ops/clash-stage"
FILES=(config.yaml geosite.dat geoip.dat country.mmdb)
LOG="${HOME}/.local/log/clash-config-push.log"
mkdir -p "$(dirname "$LOG")"

log() { echo "$(date '+%F %T') $*" >> "$LOG"; }

SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=10 -F /dev/null -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null)

log "=== push start ==="
for f in "${FILES[@]}"; do
  if [ ! -f "$SRC_DIR/$f" ]; then
    log "MISSING: $SRC_DIR/$f"
    continue
  fi
  if scp "${SSH_OPTS[@]}" "$SRC_DIR/$f" "$STAGE/$f" 2>/dev/null; then
    log "OK: $f ($(stat -f%z "$SRC_DIR/$f" 2>/dev/null || wc -c < "$SRC_DIR/$f") bytes)"
  else
    log "FAIL: $f"
  fi
done
# 标记本次分发完成（mtime），net-01 timer 据此判断是否需要 install
scp "${SSH_OPTS[@]}" /dev/null "$STAGE/.push-complete" 2>/dev/null || true
log "=== push done ==="
