#!/bin/sh
# 观察台数据同步（cron 驱动）：从 MBP 拉取 genesis 工作区的最新协作数据。
#
# 背景：世界观察台在 unit-mac-03 上运行，读本机 ~/Project/genesis-ops 副本。
# genesis 仓库的编辑点在 MBP（多 agent 并发写入），若不同步，观察台会显示陈旧世界
# （实测一度陈旧近 24 小时）。本脚本由 cron 周期执行，保持副本新鲜。
#
# 容错：MBP 休眠/离线时静默跳过，不产生告警噪音；同步失败不影响观察台运行
# （它读的是上一次成功同步的快照）。
#
# 只同步观察台实际读取的子集，排除 .git/*.zip/__pycache__，避免拉取大文件。

set -u

SRC_HOST="${GENESIS_SRC_HOST:-mbp}"
SRC_ROOT="${GENESIS_SRC_ROOT:-/Users/xiamingxing/Documents/@WorldGenesis/world-genesis-v1.0}"
DST_ROOT="${GENESIS_DST_ROOT:-$HOME/Project/genesis-ops}"
STATE="${FLEET_OPS_STATE:-$HOME/.local/state/fleet-ops}"
LOG_DIR="$STATE/genesis-sync"
mkdir -p "$LOG_DIR" "$DST_ROOT"
LOG="$LOG_DIR/sync.log"

stamp() { date -u +%FT%TZ; }

# MBP 不可达直接退出（笔记本休眠是常态，不算错误）。
if ! ssh -o BatchMode=yes -o ConnectTimeout=6 "$SRC_HOST" 'true' 2>/dev/null; then
  echo "$(stamp) [skip] $SRC_HOST 不可达" >> "$LOG"
  exit 0
fi

fail=0
sync_one() {
  _rel="$1"
  mkdir -p "$DST_ROOT/$(dirname "$_rel")"
  if rsync -az --delete \
      --exclude '.git' --exclude '*.zip' --exclude '__pycache__' --exclude '.DS_Store' \
      "$SRC_HOST:$SRC_ROOT/$_rel/" "$DST_ROOT/$_rel/" 2>>"$LOG"; then
    return 0
  fi
  fail=1
  return 1
}

sync_one "genesis-collaboration"
sync_one "round4/evidence"
sync_one "round4/collaboration"
sync_one "round3/observation/studio/evidence"

if [ "$fail" -eq 0 ]; then
  _n=$(find "$DST_ROOT/genesis-collaboration/mailbox" -name '*.json' 2>/dev/null | wc -l | tr -d ' ')
  echo "$(stamp) [ok] 同步完成 mailbox=$_n" >> "$LOG"
else
  echo "$(stamp) [FAIL] 部分子集同步失败" >> "$LOG"
fi

# 日志滚动
if [ -f "$LOG" ]; then
  _lines=$(wc -l < "$LOG" 2>/dev/null || echo 0)
  [ "$_lines" -gt 1000 ] && { tail -n 500 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"; }
fi
