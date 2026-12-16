#!/bin/sh
# 把本机 fleet-ops 快照推送到备用中枢（方案 B：备用机不自采，靠中转同步）。
#
# 背景：unit-mac-04 作为接管备用机已能跑面板三件套，但它没有任何 SSH 私钥，
# 无法自行采集（补私钥属凭据分发，不由执行者单方面做）。改用它读取主中枢产出的
# state.json 快照 —— 主中枢故障时，备用机仍持有"最后已知全舰队状态"，
# 面板不至于空白，符合 L3「可恢复」的最低要求。
#
# 方向：MBP（持有最新快照）→ 备用机。若本机就是主中枢，也可直接用。
# 幂等：目标目录不存在则创建；SSH 不可达静默跳过（不产生告警噪音）。

set -u

SRC="${FLEET_STATE_FILE:-$HOME/.local/state/fleet-ops/state.json}"
HOST="${STANDBY_HOST:-unit-mac-04}"
REMOTE_DIR="${STANDBY_STATE_DIR:-.local/state/fleet-ops}"
LOG_DIR="${FLEET_OPS_STATE:-$HOME/.local/state/fleet-ops}/standby-sync"
mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/push.log"

stamp() { date -u +%FT%TZ; }

# 只为一份新鲜快照排队
[ -f "$SRC" ] || { echo "$(stamp) [skip] 无 $SRC" >> "$LOG"; exit 0; }

# 目标机是否可达（笔记本/备用机可能离线）
if ! ssh -o BatchMode=yes -o ConnectTimeout=8 "$HOST" 'true' 2>/dev/null; then
  echo "$(stamp) [skip] $HOST 不可达" >> "$LOG"
  exit 0
fi

ssh -o BatchMode=yes -o ConnectTimeout=8 "$HOST" "mkdir -p \$HOME/$REMOTE_DIR" 2>/dev/null

if scp -q -o BatchMode=yes -o ConnectTimeout=12 "$SRC" "$HOST:$REMOTE_DIR/state.json" 2>/dev/null; then
  # 只在成功时记一行，避免每 5 分钟刷日志；用哈希判断内容是否变化
  _h=$(md5 -q "$SRC" 2>/dev/null || md5sum "$SRC" 2>/dev/null | awk '{print $1}')
  _last=$(cat "$LOG_DIR/.last_hash" 2>/dev/null || echo "")
  if [ "$_h" != "$_last" ]; then
    echo "$(stamp) [ok] 已推送 state.json 到 $HOST (hash=$_h)" >> "$LOG"
    printf '%s' "$_h" > "$LOG_DIR/.last_hash"
  fi
else
  echo "$(stamp) [FAIL] scp 失败" >> "$LOG"
fi

# 日志滚动
if [ -f "$LOG" ]; then
  _lines=$(wc -l < "$LOG" 2>/dev/null || echo 0)
  if [ "$_lines" -gt 500 ]; then
    tail -n 250 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
  fi
fi
exit 0
