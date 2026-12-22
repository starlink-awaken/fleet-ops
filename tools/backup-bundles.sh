#!/bin/sh
# 每日 git bundle 备份 + 保留最近 N 份。
#
# ## 为什么需要
# 2026-12-17 实测：~/Project/wg-backups/ 里只有 1 个**手动**生成的 bundle，
# 且没有任何 cron  ⇒ 备份完全依赖"人记得跑"，这是最脆弱的一种。
# 而且当时 /tmp 里还有一份过期 bundle（12-15，重启即失）。
#
# ## 设计
# - 用 `git bundle create --all`：含**全部分支与未推送提交**
#   （实测 origin 上没有的提交也在 bundle 里）
# - 保留最近 KEEP 份，旧的删掉（默认 7）
# - 生成后**立即做一次 verify**（`git bundle verify`）：
#   不 verify 的备份只是"有个文件"，不代表能恢复。
# - 失败时非零退出，让 cron 日志能看出来。
#
# ## 用法
#   tools/backup-bundles.sh [仓库路径] [备份目录] [保留份数]
#
# ## cron 示例（中枢或本机）
#   17 3 * * * /bin/sh $HOME/Project/fleet-ops/tools/backup-bundles.sh \
#              $HOME/Project/world-genesis-v1.0 $HOME/Project/wg-backups 7

set -u
REPO="${1:-$HOME/Project/world-genesis-v1.0}"
DEST="${2:-$HOME/Project/wg-backups}"
KEEP="${3:-7}"

[ -d "$REPO/.git" ] || { echo "不是 git 仓库: $REPO" >&2; exit 2; }
mkdir -p "$DEST" || exit 3

NAME="$(basename "$REPO")-$(date +%Y%m%dT%H%M).bundle"
OUT="$DEST/$NAME"

echo "[$(date -u +%FT%TZ)] 生成 $OUT"
if ! git -C "$REPO" bundle create "$OUT" --all; then
    echo "  ✗ bundle create 失败" >&2
    rm -f "$OUT"
    exit 4
fi

# 立即验证：不能只看文件存在
if ! git -C "$REPO" bundle verify "$OUT" >/dev/null 2>&1; then
    echo "  ✗ bundle verify 失败（文件不可用）" >&2
    rm -f "$OUT"
    exit 5
fi
echo "  ✓ verify 通过 ($(du -h "$OUT" 2>/dev/null | cut -f1))"

# 轮换：按时间倒序保留 KEEP 份
ls -1t "$DEST"/*.bundle 2>/dev/null | tail -n +$((KEEP + 1)) | while read -r old; do
    echo "  删除旧备份 $(basename "$old")"
    rm -f "$old"
done

echo "  当前保留: $(ls -1 "$DEST"/*.bundle 2>/dev/null | wc -l | tr -d ' ') 份"
exit 0
