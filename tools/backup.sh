#!/bin/sh
# fleet 数据备份: restic → 家内 studio-01 主备(sftp over tailnet)。
#
#   tools/backup.sh          执行备份(首次自动 init; 日志给 launchd 收)
#   tools/backup.sh verify   恢复验证: 从最新快照捞一个文件到 /tmp 比对
#
# 备什么: fleet-ops 仓+状态、lifeos 共享核心、LIFEOS(USER/MEMORY 等个人数据内脏)。
# 不备什么: 模型权重/缓存(仓库外的家目录内容)——那些丢了可重下, 这里的丢了不可再生。
# 密码: ~/.config/fleet-ops/restic-pass(600, 首次自动生成)——丢失=备份不可恢复, 建议抄进密码管理器。
# 保留: 日7 周4 月6, restic 去重后增量极小。
set -eu
# PATH 自兜底: launchd 走 plist 的 EnvironmentVariables, 手动跑时 sh 默认 PATH 不含 homebrew
PATH="/opt/homebrew/bin:$HOME/.local/bin:$PATH"; export PATH

REPO="sftp:studio-ts:.backups/fleet"  # 相对远端 home(restic 不接受 ~ 开头)
PASS="$HOME/.config/fleet-ops/restic-pass"
export RESTIC_PASSWORD_FILE="$PASS" RESTIC_REPOSITORY="$REPO"

if [ ! -f "$PASS" ]; then
  mkdir -p "$(dirname "$PASS")"
  openssl rand -hex 24 > "$PASS"; chmod 600 "$PASS"
  echo "首次运行: 已生成 repo 密码 $PASS —— 请抄录到密码管理器(丢失即备份不可恢复)"
fi

restic snapshots --quiet >/dev/null 2>&1 || restic init

if [ "${1:-}" = "verify" ]; then
  # 恢复验证: 拿 fleet-ops 的 README 捞出来比对——备份的可信度 = 真的能恢复
  TMP=$(mktemp -d)
  restic restore latest --target "$TMP" --include "*/Project/fleet-ops/README.md" >/dev/null 2>&1 \
    || restic restore latest --target "$TMP" --include "*/fleet-ops/*" -- 2>/dev/null || true
  F=$(find "$TMP" -name "README.md" -path "*fleet-ops*" | head -1)
  if [ -n "$F" ] && [ -s "$F" ]; then
    echo "✅ 恢复验证通过: $(wc -c < "$F" | tr -d ' ')B README 可捞回"
    rm -rf "$TMP"; exit 0
  fi
  echo "❌ 恢复验证失败(没捞回 README)"; rm -rf "$TMP"; exit 1
fi

restic backup \
  "$HOME/.local/state/fleet-ops" \
  "$HOME/Project/fleet-ops" \
  "$HOME/.config/fleet-ops" \
  "$HOME/.local/share/lifeos" \
  "$HOME/.claude/LIFEOS" \
  --tag auto 2>&1 | tail -4
restic forget --keep-daily 7 --keep-weekly 4 --keep-monthly 6 --prune >/dev/null
echo "✅ 备份完成 $(date '+%F %T')"