#!/usr/bin/env bash
# sync_unit_mac02_nodelink.sh —— 把「code-server node 软链自愈作业」下发到 unit-mac-02。
#
# 体例与 scripts/sync_unit_mac03.sh 一致:
#   --check   只读对账（脚本 / plist / 作业 三层漂移；有漂移 exit 1）
#   默认      同步文件 + 装/刷 LaunchAgent + 立即跑一轮 + 三层校验
#
# ⚠ 不需要 sudo: 落点是**用户域** LaunchAgent（~/.local/bin 与 ~/Library/LaunchAgents）;
#   且被管的 Cellar 目录（libexec/lib/vscode）属主就是本用户 ⇒ 补软链也不需要 sudo。
#   ⚠ 与 unit-mac-04 的系统域作业不同（那边要 /Library/LaunchAgents + sudo）。
#
# ⚠ 幂等契约: 文件内容与已装一致 ⇒ 不写盘、不留 .bak; plist 已加载 ⇒ 不 bootout/bootstrap
#   ⇒ 连跑两次的第二次是零副作用。
#
# ⚠ 远端脚本一律用「heredoc + 位置参数」下发（路径作为 $1 传进去）:
#   避免本地/远端双层引号嵌套把远端引号吃掉（既坑 shellcheck 又坑路径含空格）。
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC_SCRIPT="$REPO_ROOT/tools/ensure_code_server_node_link.sh"
SRC_PLIST="$REPO_ROOT/hosts/unit-mac-02/launchd/com.fleetops.code-server-nodelink.plist"
HOST="${FLEETOPS_TARGET_HOST:-unit-mac-02}"
LABEL="com.fleetops.code-server-nodelink"
MODE=push

while [[ $# -gt 0 ]]; do
  case "$1" in
    --check) MODE=check; shift ;;
    -h|--help) sed -n "2,15p" "$0"; exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

[[ -f "$SRC_SCRIPT" ]] || { echo "缺少源脚本: $SRC_SCRIPT" >&2; exit 3; }
[[ -f "$SRC_PLIST" ]]  || { echo "缺少源 plist: $SRC_PLIST" >&2; exit 3; }

REMOTE_HOME="$(ssh -o BatchMode=yes -o ConnectTimeout=25 "$HOST" 'printf %s "$HOME"')"
[[ -n "$REMOTE_HOME" ]] || { echo "取不到远端 HOME" >&2; exit 4; }
REMOTE_BIN="$REMOTE_HOME/.local/bin/code-server-nodelink.sh"
REMOTE_PLIST="$REMOTE_HOME/Library/LaunchAgents/$LABEL.plist"

# 渲染 plist 占位符（本地渲染 ⇒ 远端文件里不残留 __HOME__）
rendered="$(mktemp)"
trap 'rm -f "$rendered"' EXIT
sed -e "s|__HOME__|$REMOTE_HOME|g" -e "s|__USER__|$(id -un)|g" "$SRC_PLIST" > "$rendered"

local_script_sha="$(sha256sum "$SRC_SCRIPT" | cut -d" " -f1)"
local_plist_sha="$(sha256sum "$rendered" | cut -d" " -f1)"

echo ">> 读取远端三层状态"
remote_state="$(ssh -o BatchMode=yes -o ConnectTimeout=25 "$HOST" bash -s -- "$REMOTE_BIN" "$REMOTE_PLIST" "$LABEL" <<'REMOTE_EOF'
b=""
p=""
l=0
if [ -f "$1" ]; then b=$(sha256sum "$1" | cut -d" " -f1); fi
if [ -f "$2" ]; then p=$(sha256sum "$2" | cut -d" " -f1); fi
if launchctl print "gui/$(id -u)/$3" >/dev/null 2>&1; then l=1; fi
printf "%s %s %s" "$b" "$p" "$l"
REMOTE_EOF
)"
read -r remote_bin_sha remote_plist_sha remote_loaded <<< "$remote_state"

echo "== 三层对账 =="
echo "  脚本 sha:  本地 $local_script_sha / 远端 ${remote_bin_sha:-缺失}"
echo "  plist sha: 本地 $local_plist_sha / 远端 ${remote_plist_sha:-缺失}"
echo "  作业加载:  ${remote_loaded:-0}（1=已加载）"

drift=0
[[ "$remote_bin_sha" == "$local_script_sha" ]] || drift=1
[[ "$remote_plist_sha" == "$local_plist_sha" ]] || drift=1
[[ "$remote_loaded" == "1" ]] || drift=1

if [[ "$MODE" == check ]]; then
  if [[ "$drift" == 0 ]]; then
    echo "OK 无漂移"
    exit 0
  fi
  echo "DRIFT 有漂移（见上）"
  exit 1
fi

if [[ "$remote_bin_sha" != "$local_script_sha" ]]; then
  echo ">> 同步脚本 → $REMOTE_BIN"
  ssh -o BatchMode=yes -o ConnectTimeout=25 "$HOST" bash -s -- "$REMOTE_BIN" <<'REMOTE_EOF'
set -e
mkdir -p "$(dirname "$1")"
REMOTE_EOF
  scp -q "$SRC_SCRIPT" "$HOST:$REMOTE_BIN"
  ssh -o BatchMode=yes -o ConnectTimeout=25 "$HOST" chmod 755 "$REMOTE_BIN"
else
  echo ">> 脚本已一致，不写盘"
fi

if [[ "$remote_plist_sha" != "$local_plist_sha" ]]; then
  echo ">> 安装 plist → $REMOTE_PLIST"
  ssh -o BatchMode=yes -o ConnectTimeout=25 "$HOST" bash -s -- "$REMOTE_PLIST" "$LABEL" <<'REMOTE_EOF'
set -e
mkdir -p "$(dirname "$1")"
launchctl bootout "gui/$(id -u)/$2" >/dev/null 2>&1 || true
REMOTE_EOF
  scp -q "$rendered" "$HOST:$REMOTE_PLIST"
  ssh -o BatchMode=yes -o ConnectTimeout=25 "$HOST" bash -s -- "$REMOTE_PLIST" <<'REMOTE_EOF'
set -e
launchctl bootstrap "gui/$(id -u)" "$1"
REMOTE_EOF
else
  echo ">> plist 已一致，不写盘"
  if [[ "$remote_loaded" != "1" ]]; then
    ssh -o BatchMode=yes -o ConnectTimeout=25 "$HOST" bash -s -- "$REMOTE_PLIST" <<'REMOTE_EOF'
set -e
launchctl bootstrap "gui/$(id -u)" "$1"
REMOTE_EOF
  fi
fi

echo ">> 立即跑一轮（kickstart）"
ssh -o BatchMode=yes -o ConnectTimeout=25 "$HOST" bash -s -- "$LABEL" <<'REMOTE_EOF'
launchctl kickstart "gui/$(id -u)/$1" 2>/dev/null || true
REMOTE_EOF
sleep 3

echo "== 装后校验 =="
ssh -o BatchMode=yes -o ConnectTimeout=25 "$HOST" bash -s -- "$REMOTE_BIN" "$LABEL" <<'REMOTE_EOF'
set -e
echo "  软链体检:"
/bin/sh "$1" --check
echo "  软链现状:"
prefix=$(/opt/homebrew/bin/brew --prefix code-server 2>/dev/null || echo /opt/homebrew/opt/code-server)
ls -la "$prefix/libexec/lib/vscode/node"
echo "  作业状态:"
launchctl print "gui/$(id -u)/$2" 2>/dev/null | grep -E "state =|path =|runs =" | head -4
REMOTE_EOF
echo ">> 完成"
