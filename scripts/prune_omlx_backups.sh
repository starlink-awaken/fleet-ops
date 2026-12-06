#!/usr/bin/env bash
# prune_omlx_backups.sh —— 清掉部署留下的历史备份, 只保留最近 N 份。
#
# 为什么需要它(2026-12-06 实测):
#   sync_omlx_volume.sh 每次部署都先 `cp -p <目标> <目标>.bak-<时间戳>`, 但**从不清理**
#   ⇒ 卷上 /Volumes/Model/omlx/bin/ 堆了 140 个 .bak-* 文件(同一目录里还有
#   .bak-buildcmd-/.bak-cli- 这类别的旧备份), 人工排查要先过滤一遍噪音。
#   备份是**给人回滚用的**, 留最近 3 份足够; 无限堆积不是"保险"而是"没人敢删"。
#
# 约定(这三条决定了"只删自己造的、绝不误伤"):
#   ① 只删本脚本这套命名造出来的备份: <basename>.bak-YYYYMMDD-HHMMSS
#      (8 位日期 + 连字符 + 6 位时间) ⇒ 同目录下手写的 .bak / .bak-buildcmd- 等不受影响。
#   ② 按**文件名里的时间戳**排序(不是 mtime)⇒ 与备份产生顺序一致, 不受 cp -p 影响。
#   ③ 按 basename 精确匹配 ⇒ 不会跨目标串(omlx 与 omlx-guard 是两个不同的 basename)。
#
# 用法:
#   prune_omlx_backups.sh --keep 3 --target /Volumes/Model/omlx/bin/omlx
#   prune_omlx_backups.sh --keep 3 --target a --target b --target c
#   prune_omlx_backups.sh --keep 0 --target a        # 0 = 全删
#   prune_omlx_backups.sh --count --target a          # 只报数量, 不删
#
# 退出码: 0 = 正常; 2 = 参数错。
set -euo pipefail

KEEP=3
COUNT_ONLY=0
TARGETS=()

while [ $# -gt 0 ]; do
  case "$1" in
    --keep)   KEEP="${2:-}"; shift 2 ;;
    --count)  COUNT_ONLY=1; shift ;;
    --target) TARGETS+=("${2:-}"); shift 2 ;;
    -h|--help) sed -n '2,26p' "$0"; exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

case "$KEEP" in
  ''|*[!0-9]*) echo "--keep 必须是非负整数" >&2; exit 2 ;;
esac

if [ "${#TARGETS[@]}" -eq 0 ]; then
  echo "至少要一个 --target" >&2
  exit 2
fi

# 该 basename 造出来的备份文件名(按时间戳倒序)。
# ⚠ 用 case 的 glob 而不是 grep -E: basename 里可能有正则元字符
#   (omlx_loadplan.py 的点), case 不需要转义 ⇒ 不会误匹配。
backups_of() {
  dir="$1"; base="$2"
  [ -d "$dir" ] || return 0
  find "$dir" -maxdepth 1 -type f -name "$base.bak-*" -print 2>/dev/null | while IFS= read -r f; do
    b="$(basename -- "$f")"
    case "$b" in
      "$base".bak-[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]-[0-9][0-9][0-9][0-9][0-9][0-9])
        printf '%s\n' "$b" ;;
    esac
  done | sort -r
}

total_removed=0
for target in "${TARGETS[@]}"; do
  [ -n "$target" ] || continue
  # 允许 "~/.ssh/authorized_keys" 这种写法 ⇒ 展开成当前用户的家目录
  # (部署脚本在两台机上跑, 家目录路径不该在调用方硬编)。
  # shellcheck disable=SC2088  # 有意: "~" 就是要留到运行时由本脚本展开
  case "$target" in
    "~/"*) target="$HOME/${target#\~/}" ;;
  esac
  dir="$(dirname -- "$target")"
  base="$(basename -- "$target")"
  list="$(backups_of "$dir" "$base")"
  count="$(printf '%s' "$list" | grep -c . || true)"
  if [ "$COUNT_ONLY" -eq 1 ]; then
    printf '%s %s\n' "$count" "$target"
    continue
  fi
  if [ "$count" -le "$KEEP" ]; then
    printf '  保留 %s 备份 %s 份 (≤%s, 不动)\n' "$target" "$count" "$KEEP"
    continue
  fi
  removed=0
  printf '%s\n' "$list" | tail -n "+$((KEEP + 1))" | while IFS= read -r f; do
    [ -n "$f" ] || continue
    rm -f "$dir/$f"
    printf '  删备份 %s/%s\n' "$dir" "$f"
  done
  removed=$((count - KEEP))
  total_removed=$((total_removed + removed))
  printf '  %s: %s → %s 份\n' "$target" "$count" "$KEEP"
done

if [ "$COUNT_ONLY" -eq 0 ]; then
  printf '共清理 %s 份历史备份(保留最近 %s 份)\n' "$total_removed" "$KEEP"
fi
