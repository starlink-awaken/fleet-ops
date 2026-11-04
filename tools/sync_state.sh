#!/bin/sh
# 在非 hub 的机器上,从 hub 拉取状态文件供本机 SwiftBar 展示(只读镜像)。
#   用法: sync_state.sh            读 ~/.config/fleet-ops/hub 作为 hub 的 ssh 别名
# 由 launchd 每分钟调用。hub 自己不需要跑。
set -eu

CONF="${FLEET_OPS_CONFIG:-$HOME/.config/fleet-ops}"
DEST="${FLEET_OPS_STATE:-$HOME/.local/state/fleet-ops}"
HUB=$(cat "$CONF/hub" 2>/dev/null || true)
[ -n "$HUB" ] || { echo "未配置 $CONF/hub" >&2; exit 2; }

mkdir -p "$DEST"
# 文件可能还不存在(例如从未有过告警),rsync 返回 23 属于正常,不当作失败
for f in state.json history.jsonl alerts.json v6_exposure.json drift.json jobs-all.jsonl; do
  rsync -a --timeout=10 -e "ssh -o BatchMode=yes -o ConnectTimeout=8" \
    "$HUB:.local/state/fleet-ops/$f" "$DEST/$f" 2>/dev/null || true
done
# hub 自己的任务事件,镜像到本机时改名,避免覆盖本机自己的 jobs.jsonl
rsync -a --timeout=10 -e "ssh -o BatchMode=yes -o ConnectTimeout=8" \
  "$HUB:.local/state/fleet-ops/jobs.jsonl" "$DEST/jobs-hub.jsonl" 2>/dev/null || true
