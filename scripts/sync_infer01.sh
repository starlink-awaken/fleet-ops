#!/usr/bin/env bash
# sync_infer01.sh —— 把仓内 hosts/infer-01/ 的 doc-backup 服务同步到本机 infer-01（MBP）。
#
# 部署落点（用户域，无需 sudo）：
#   hosts/infer-01/bin/doc-backup                  -> ~/.local/bin/doc-backup (755)
#   hosts/infer-01/conf/doc-backup.toml            -> ~/.config/fleet-ops/doc-backup.toml
#   hosts/infer-01/launchd/*.plist.tmpl (__HOME__) -> ~/Library/LaunchAgents/*.plist
#     （含 server / run / archive-index / archive-verify 四个用户域 LaunchAgent；tunnel 已于
#      2026-12-17 迁至 unit-mac-04，模板见 hosts/unit-mac-04/launchd/）
#
# 幂等契约：内容一致的文件不重写（mtime 不变）；plist 内容一致且已加载则不动
#           launchd 作业。--check 只比对漂移，不写任何东西（退出码 1 = 有漂移）。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CHECK=0
if [ "${1:-}" = "--check" ]; then
  CHECK=1
fi

UID_NUM="$(id -u)"
DRIFT=0
CHANGED_FILES=0

say() { printf '%s\n' "$*"; }

install_file() {
  local src="$1" dst="$2" mode="$3"
  local need=0
  if [ ! -f "$dst" ]; then
    need=1
  elif ! cmp -s "$src" "$dst"; then
    need=1
  elif [ "$(stat -f '%Lp' "$dst")" != "${mode#0}" ] && [ "$(stat -f '%OLp' "$dst")" != "$mode" ]; then
    need=1
  fi
  if [ "$need" = "0" ]; then
    return 0
  fi
  if [ "$CHECK" = "1" ]; then
    say "[drift] $dst 与 $src 不一致或缺失"
    DRIFT=1
    return 0
  fi
  mkdir -p "$(dirname "$dst")"
  local tmp="${dst}.tmp.$$"
  cp "$src" "$tmp"
  chmod "$mode" "$tmp"
  mv -f "$tmp" "$dst"
  CHANGED_FILES=$((CHANGED_FILES + 1))
  say "[sync] $dst <- $src"
}

# 1. bin
install_file "$ROOT/hosts/infer-01/bin/doc-backup" "$HOME/.local/bin/doc-backup" 755

# 1b. lib（doc-backup 的只读模块包；与部署后的 bin 相对布局一致：~/.local/lib/doc_backup）
for src_py in "$ROOT"/hosts/infer-01/lib/doc_backup/*.py; do
  [ -f "$src_py" ] || continue
  install_file "$src_py" "$HOME/.local/lib/doc_backup/$(basename "$src_py")" 644
done

# 2. conf
install_file "$ROOT/hosts/infer-01/conf/doc-backup.toml" "$HOME/.config/fleet-ops/doc-backup.toml" 644

# 3. launchd plists
#    固定服务端解释器为 Homebrew python3.13（__PYTHON__）：python3.15 在高并发 daemon 线程 +
#    socket 场景存在线程启动死锁；可用 DOC_BACKUP_PYTHON 覆盖（仅影响 server plist 渲染）。
PYTHON_BIN="${DOC_BACKUP_PYTHON:-/opt/homebrew/bin/python3.13}"
# 暂停标记：存在时 run 作业保持 bootout（不自动 bootstrap，--check 也不报未加载漂移）。
RUN_PAUSE_MARKER="$HOME/.local/state/doc-backup/run.paused"
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
for tmpl in "$ROOT"/hosts/infer-01/launchd/*.plist.tmpl; do
  base="$(basename "$tmpl" .tmpl)"
  label="${base%.plist}"
  dst="$HOME/Library/LaunchAgents/$base"
  rendered="$(mktemp "${TMPDIR:-/tmp}/doc-backup-plist.XXXXXX")"
  sed -e "s|__HOME__|$HOME|g" -e "s|__PYTHON__|$PYTHON_BIN|g" "$tmpl" > "$rendered"

  changed=0
  if [ ! -f "$dst" ] || ! cmp -s "$rendered" "$dst"; then
    changed=1
    if [ "$CHECK" = "1" ]; then
      say "[drift] $dst 与渲染后的 $tmpl 不一致或缺失"
      DRIFT=1
    else
      tmp="${dst}.tmp.$$"
      cp "$rendered" "$tmp"
      chmod 644 "$tmp"
      mv -f "$tmp" "$dst"
      CHANGED_FILES=$((CHANGED_FILES + 1))
      say "[sync] $dst <- $tmpl"
    fi
  fi

  loaded=0
  if launchctl print "gui/$UID_NUM/$label" >/dev/null 2>&1; then
    loaded=1
  fi
  paused=0
  if [ "$label" = "com.fleetops.doc-backup-run" ] && [ -f "$RUN_PAUSE_MARKER" ]; then
    paused=1
  fi

  if [ "$CHECK" = "1" ]; then
    if [ "$loaded" = "0" ] && [ "$paused" = "0" ]; then
      say "[drift] launchd 作业未加载: $label"
      DRIFT=1
    fi
  elif [ "$changed" = "1" ] || { [ "$loaded" = "0" ] && [ "$paused" = "0" ]; }; then
    launchctl bootout "gui/$UID_NUM/$label" >/dev/null 2>&1 || true
    # bootout 后 launchd 可能尚未摘除旧作业，立即 bootstrap 偶发 EIO；短暂重试。
    loaded_ok=0
    for _attempt in 1 2 3 4 5; do
      if launchctl bootstrap "gui/$UID_NUM" "$dst" 2>/dev/null; then
        loaded_ok=1
        break
      fi
      sleep 1
    done
    if [ "$loaded_ok" = "1" ]; then
      say "[load] $label"
    else
      say "[FAIL] launchctl bootstrap 失败: $label（可能需要在图形登录会话里手动执行）" >&2
      rm -f "$rendered"
      exit 2
    fi
  fi
  rm -f "$rendered"
done

if [ "$CHECK" = "1" ]; then
  if [ "$DRIFT" = "1" ]; then
    say "[check] 有漂移"
    exit 1
  fi
  say "[check] 无漂移"
  exit 0
fi
say "[done] 同步完成（更新文件数: $CHANGED_FILES）"
