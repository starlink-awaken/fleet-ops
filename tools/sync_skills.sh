#!/usr/bin/env bash
# 按 config/skills-core.txt 把来源目录里的 skill 软链到 ~/.claude/skills(幂等)。
# 来源默认是 git 真源 dotfiles/sharedconf/Skills-Common(2026-11-06 起脱离 iCloud:
# iCloud 容器一旦未登录/未同步,读取会阻塞而非报错,直接把 claude 启动拖死)。
# 只管理"指向来源目录"的软链;遇到同名的实体目录/其他软链一律跳过并报告,不覆盖。
# 用法: sync_skills.sh [--dry-run] [--prune]   (--prune: 删除指向来源目录但已不在清单里的软链)
set -euo pipefail

SRC="${SKILLS_SRC:-$HOME/dotfiles/sharedconf/Skills-Common}"
DST="${SKILLS_DST:-$HOME/.claude/skills}"
LIST="$(cd "$(dirname "$0")/.." && pwd)/config/skills-core.txt"
dry=0; prune=0
for a in "$@"; do case "$a" in --dry-run) dry=1 ;; --prune) prune=1 ;; *) echo "未知参数: $a" >&2; exit 2 ;; esac; done

[[ -d "$SRC" ]] || { echo "来源目录不存在: $SRC(dotfiles 未拉取或 sharedconf 缺失?)" >&2; exit 1; }
run() { if (( dry )); then echo "[dry-run] $*"; else "$@"; fi; }
run mkdir -p "$DST"

rc=0; declare -a want=()
while IFS= read -r name; do
  name="${name%%#*}"; name="${name//[[:space:]]/}"
  [[ -z "$name" ]] && continue
  want+=("$name")
  if [[ ! -f "$SRC/$name/SKILL.md" ]]; then echo "✗ $name: 来源里没有 SKILL.md"; rc=1; continue; fi
  link="$DST/$name"
  if [[ -L "$link" ]]; then
    if [[ "$(readlink "$link")" == "$SRC/$name" ]]; then echo "= $name"; else echo "! $name: 已有指向别处的软链,跳过($(readlink "$link"))"; rc=1; fi
  elif [[ -e "$link" ]]; then
    echo "! $name: 已有同名实体,跳过"; rc=1
  else
    run ln -s "$SRC/$name" "$link"; echo "+ $name"
  fi
done < "$LIST"

if (( prune )); then
  for l in "$DST"/*; do
    [[ -L "$l" ]] || continue
    t="$(readlink "$l")"; [[ "$t" == "$SRC/"* ]] || continue
    n="$(basename "$l")"
    if ! grep -Fxq "$n" < <(printf '%s\n' "${want[@]}"); then run rm "$l"; echo "- $n(已不在清单)"; fi
  done
fi
exit $rc
