#!/bin/sh
# fleet-ops 清单同步（cron 驱动）：把 MBP 上的权威 inventory 与生成工件同步到中枢节点。
#
# 背景（2026-12-09 实测）：unit-mac-03 是采集中枢，HawkUI 启动时加载 inventory/hosts.toml。
# 清单在 MBP 上编辑后未同步到中枢，导致新接入的云 VPS 在拓扑视图里显示为 unmanaged
# （实测 cloud-vps-01/02/03 均未识别）。本脚本周期同步，消除配置漂移。
#
# 安全：
#   - 只同步 inventory/hosts.toml 与 generated/（清单及其派生工件），不动代码与配置。
#   - 若中枢侧这两个路径存在未提交改动，静默跳过并在日志说明（不覆盖他人工作）。
#   - MBP 不可达时静默退出。

set -u

SRC_HOST="${FLEET_SRC_HOST:-mbp}"
SRC_REPO="${FLEET_SRC_REPO:-/Users/xiamingxing/Project/fleet-ops}"
DST_REPO="${FLEET_REPO:-$HOME/Project/fleet-ops}"
STATE="${FLEET_OPS_STATE:-$HOME/.local/state/fleet-ops}"
LOG_DIR="$STATE/inventory-sync"
mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/sync.log"

stamp() { date -u +%FT%TZ; }

# 源与目标路径在两台机器上恰好相同(都叫 ~/Project/fleet-ops), 不能靠路径比较判断。
# 改用主机名: 若本机就是源主机, 无需同步。
_me=$(hostname -s 2>/dev/null || hostname)
if [ "$_me" = "$SRC_HOST" ]; then exit 0; fi

if ! ssh -o BatchMode=yes -o ConnectTimeout=6 "$SRC_HOST" 'true' 2>/dev/null; then
  echo "$(stamp) [skip] $SRC_HOST 不可达" >> "$LOG"
  exit 0
fi

# 防止覆盖他人工作：只有当中枢侧文件仍等于【上次同步时的 hash】才允许覆盖。
# 中枢上的 inventory/generated 是同步产物(只读副本), 通常处于未提交状态,
# 因此不能用 git status 判断; 改为比对内容 hash 更准确。
LAST_HASH_FILE="$LOG_DIR/.last_synced_hash"
current_hash() {
  md5 -q "$1" 2>/dev/null || md5sum "$1" 2>/dev/null | awk '{print $1}'
}
_cur=$(current_hash "$DST_REPO/inventory/hosts.toml")
_last=$(cat "$LAST_HASH_FILE" 2>/dev/null || echo "")
if [ -n "$_cur" ] && [ -n "$_last" ] && [ "$_cur" != "$_last" ]; then
  echo "$(stamp) [skip] 中枢 hosts.toml 已被本地修改(hash 变化), 不同步以免覆盖" >> "$LOG"
  exit 0
fi

fail=0
rsync -az "$SRC_HOST:$SRC_REPO/inventory/hosts.toml" "$DST_REPO/inventory/hosts.toml" 2>>"$LOG" || fail=1
rsync -az --delete --exclude '.DS_Store' "$SRC_HOST:$SRC_REPO/generated/" "$DST_REPO/generated/" 2>>"$LOG" || fail=1

if [ "$fail" -eq 0 ]; then
  _h=$(current_hash "$DST_REPO/inventory/hosts.toml")
  if [ "$_h" != "$_last" ]; then
    echo "$(stamp) [ok] 清单已同步 hash=${_h}" >> "$LOG"
    printf '%s' "$_h" > "$LAST_HASH_FILE"
  fi
else
  echo "$(stamp) [FAIL] 清单同步失败" >> "$LOG"
fi

# 日志滚动
if [ -f "$LOG" ]; then
  _lines=$(wc -l < "$LOG" 2>/dev/null || echo 0)
  if [ "$_lines" -gt 500 ]; then
    tail -n 250 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
  fi
fi

exit 0
