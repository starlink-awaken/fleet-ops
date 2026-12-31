#!/bin/sh
# 将中枢产出的 standby-uptime.jsonl 原子同步到 unit-ops-01 的 services-api 读取目录。
# 背景：services-api（svc:services-api）已迁移至 unit-ops-01 提供，其 /v1/standby 读取本地
# ~/.local/state/fleet-ops/standby-uptime.jsonl，而原有跨机文件同步清单不含该文件，导致 VIP 接口
# 恒返回 samples=0（2026-12-31 实测：unit-ops-01 为 0，中枢 mac-03 为 417 条）。
# rsync 单文件默认写临时文件后 rename，读端不会看到半截 JSONL；源缺失/为空时跳过不报错。
set -u

SRC="${STANDBY_SYNC_SRC:-$HOME/.local/state/fleet-ops/standby-uptime.jsonl}"
DST_HOST="${STANDBY_SYNC_DST_HOST:-ops@100.111.221.105}"
DST_DIR="${STANDBY_SYNC_DST_DIR:-/home/ops/.local/state/fleet-ops}"
RSYNC_BIN="${STANDBY_SYNC_RSYNC_BIN:-rsync}"

if [ ! -s "$SRC" ]; then
  echo "$(date -u +%FT%TZ) [skip] standby-uptime source missing or empty: $SRC"
  exit 0
fi

exec "$RSYNC_BIN" -az --timeout=15 -e "ssh -F /dev/null -o BatchMode=yes -o ConnectTimeout=8" -- "$SRC" "$DST_HOST:$DST_DIR/"
