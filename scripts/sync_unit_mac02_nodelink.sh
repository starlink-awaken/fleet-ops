#!/usr/bin/env bash
# sync_unit_mac02_nodelink.sh —— 把「code-server node 依赖自愈」整套装到 unit-mac-02。
#
# 本次下发的四件套:
#   ① tools/ensure_code_server_node_link.sh   → ~/.local/bin/code-server-nodelink.sh（守卫）
#   ② tools/install_standalone_node.sh         → ~/.local/bin/install-standalone-node.sh（装独立 node）
#   ③ hosts/unit-mac-02/launchd/code-server-launcher.sh → ~/.local/bin/code-server-launcher.sh（启动器）
#   ④ hosts/unit-mac-02/launchd/com.fleetops.code-server-nodelink.plist → ~/Library/LaunchAgents/
#
# 另有**独立 node 运行时** ~/.local/share/fleet-ops/runtime/node/bin/node（由 ② 安装，
# 从 nodejs.org 官方包取、校验 sha256）⇒ code-server 的 node 依赖**不在 Homebrew Cellar 内**。
#
# 体例与 scripts/sync_unit_mac03.sh 一致:
#   --check   只读对账（五层漂移；有漂移 exit 1）
#   默认      同步文件 + 装/刷 LaunchAgent + 立即跑一轮 + 五层校验
#
# ⚠ 不需要 sudo: 落点是**用户域** LaunchAgent（~/.local/bin 与 ~/Library/LaunchAgents）;
#   且被管的 Cellar 目录（libexec/lib/vscode）属主就是本用户 ⇒ 补软链也不需要 sudo。
#   ⚠ **系统域**守护进程（com.local.code-server）的解释器切换**需要 root** ⇒ 属主本机执行
#   scripts/install_code_server_launcher_daemon.sh --apply --home <家目录>（本脚本只负责部署启动器）。
#
# ⚠ 幂等契约: 文件内容与已装一致 ⇒ 不写盘、不留 .bak; plist 已加载 ⇒ 不 bootout/bootstrap
#   ⇒ 连跑两次的第二次是零副作用。
#
# ⚠ 远端脚本一律用「heredoc + 位置参数」下发（路径作为 $1 传进去）:
#   避免本地/远端双层引号嵌套把远端引号吃掉（既坑 shellcheck 又坑路径含空格）。
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC_SCRIPT="$REPO_ROOT/tools/ensure_code_server_node_link.sh"
SRC_INSTALLER="$REPO_ROOT/tools/install_standalone_node.sh"
SRC_PLIST="$REPO_ROOT/hosts/unit-mac-02/launchd/com.fleetops.code-server-nodelink.plist"
SRC_LAUNCHER="$REPO_ROOT/hosts/unit-mac-02/launchd/code-server-launcher.sh"
SRC_ROOT_INSTALLER="$REPO_ROOT/scripts/install_code_server_launcher_daemon.sh"
HOST="${FLEETOPS_TARGET_HOST:-unit-mac-02}"
LABEL="com.fleetops.code-server-nodelink"
MODE=push
TARBALL=""
FROM_LOCAL=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --check) MODE=check; shift ;;
    --tarball) TARBALL="${2:-}"; shift 2 ;;
    --from-local) FROM_LOCAL="${2:-}"; shift 2 ;;
    -h|--help) sed -n "2,29p" "$0"; exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

# ⚠ --tarball: **家侧已备好的** node 发行包路径。
#   为什么需要: 实测单位站到 nodejs.org 只有 ~165KB/s（家侧 2.2MB/s，差 13 倍）⇒
#   50MB 的包在站侧单次 300s 只到 99% ⇒ 改为「家侧下载+校验 → scp 过去 → 站侧离线安装」。
#   安装器仍会**独立校验 sha256** ⇒ 传输链路上多一道保险。

for f in "$SRC_SCRIPT" "$SRC_INSTALLER" "$SRC_PLIST" "$SRC_LAUNCHER" "$SRC_ROOT_INSTALLER"; do
  [[ -f "$f" ]] || { echo "缺少源文件: $f" >&2; exit 3; }
done

REMOTE_HOME="$(ssh -o BatchMode=yes -o ConnectTimeout=25 "$HOST" 'printf %s "$HOME"')"
[[ -n "$REMOTE_HOME" ]] || { echo "取不到远端 HOME" >&2; exit 4; }
REMOTE_BIN="$REMOTE_HOME/.local/bin/code-server-nodelink.sh"
REMOTE_INSTALLER="$REMOTE_HOME/.local/bin/install-standalone-node.sh"
REMOTE_LAUNCHER="$REMOTE_HOME/.local/bin/code-server-launcher.sh"
REMOTE_ROOT_INSTALLER="$REMOTE_HOME/.local/bin/install-code-server-launcher-daemon.sh"
REMOTE_PLIST="$REMOTE_HOME/Library/LaunchAgents/$LABEL.plist"
RUNTIME_DIR="$REMOTE_HOME/.local/share/fleet-ops/runtime/node"
RUNTIME_NODE="$RUNTIME_DIR/bin/node"

# 渲染 plist / launcher 的占位符（本地渲染 ⇒ 远端文件里不残留 __HOME__）
rendered_plist="$(mktemp)"
rendered_launcher="$(mktemp)"
trap 'rm -f "$rendered_plist" "$rendered_launcher"' EXIT
sed -e "s|__HOME__|$REMOTE_HOME|g" -e "s|__USER__|$(id -un)|g" "$SRC_PLIST" > "$rendered_plist"
sed -e "s|__HOME__|$REMOTE_HOME|g" -e "s|__USER__|$(id -un)|g" "$SRC_LAUNCHER" > "$rendered_launcher"

local_script_sha="$(sha256sum "$SRC_SCRIPT" | cut -d" " -f1)"
local_installer_sha="$(sha256sum "$SRC_INSTALLER" | cut -d" " -f1)"
local_plist_sha="$(sha256sum "$rendered_plist" | cut -d" " -f1)"
local_launcher_sha="$(sha256sum "$rendered_launcher" | cut -d" " -f1)"
local_root_installer_sha="$(sha256sum "$SRC_ROOT_INSTALLER" | cut -d" " -f1)"

echo ">> 读取远端五层状态"
remote_state="$(ssh -o BatchMode=yes -o ConnectTimeout=25 "$HOST" bash -s -- "$REMOTE_BIN" "$REMOTE_INSTALLER" "$REMOTE_PLIST" "$REMOTE_LAUNCHER" "$LABEL" "$RUNTIME_NODE" "$REMOTE_ROOT_INSTALLER" <<'REMOTE_EOF'
b=""
i=""
p=""
l=""
j=0
n=""
if [ -f "$1" ]; then b=$(sha256sum "$1" | cut -d" " -f1); fi
if [ -f "$2" ]; then i=$(sha256sum "$2" | cut -d" " -f1); fi
if [ -f "$3" ]; then p=$(sha256sum "$3" | cut -d" " -f1); fi
if [ -f "$4" ]; then l=$(sha256sum "$4" | cut -d" " -f1); fi
if launchctl print "gui/$(id -u)/$5" >/dev/null 2>&1; then j=1; fi
if [ -x "$6" ]; then n=$("$6" --version 2>/dev/null || echo UNKNOWN); fi
r=""
if [ -f "$7" ]; then r=$(sha256sum "$7" | cut -d" " -f1); fi
printf "%s|%s|%s|%s|%s|%s|%s" "$b" "$i" "$p" "$l" "$j" "$n" "$r"
REMOTE_EOF
)"
# ⚠ 用 | 作分隔符: 默认 IFS 会把**空字段折叠掉**（空格分隔时 plist sha 会被读成作业加载位）
IFS='|' read -r remote_bin_sha remote_installer_sha remote_plist_sha remote_launcher_sha remote_loaded remote_node remote_root_sha <<< "$remote_state"

echo "== 五层对账 =="
echo "  守卫脚本 sha:   本地 $local_script_sha / 远端 ${remote_bin_sha:-缺失}"
echo "  安装器 sha:     本地 $local_installer_sha / 远端 ${remote_installer_sha:-缺失}"
echo "  plist sha:      本地 $local_plist_sha / 远端 ${remote_plist_sha:-缺失}"
echo "  启动器 sha:     本地 $local_launcher_sha / 远端 ${remote_launcher_sha:-缺失}"
echo "  作业加载:       ${remote_loaded:-0}（1=已加载）"
echo "  独立 node:      ${remote_node:-缺失}（${RUNTIME_NODE}）"
echo "  root 安装器:    本地 $local_root_installer_sha / 远端 ${remote_root_sha:-缺失}"

drift=0
[[ "$remote_bin_sha" == "$local_script_sha" ]] || drift=1
[[ "$remote_installer_sha" == "$local_installer_sha" ]] || drift=1
[[ "$remote_plist_sha" == "$local_plist_sha" ]] || drift=1
[[ "$remote_launcher_sha" == "$local_launcher_sha" ]] || drift=1
[[ "$remote_loaded" == "1" ]] || drift=1
[[ -n "$remote_node" ]] || drift=1
[[ "$remote_root_sha" == "$local_root_installer_sha" ]] || drift=1

if [[ "$MODE" == check ]]; then
  if [[ "$drift" == 0 ]]; then
    echo "OK 无漂移"
    exit 0
  fi
  echo "DRIFT 有漂移（见上）"
  exit 1
fi

push_file() {
  local src="$1" dst="$2"
  ssh -o BatchMode=yes -o ConnectTimeout=25 "$HOST" bash -s -- "$dst" <<'REMOTE_EOF'
set -e
mkdir -p "$(dirname "$1")"
REMOTE_EOF
  scp -q "$src" "$HOST:$dst"
  ssh -o BatchMode=yes -o ConnectTimeout=25 "$HOST" chmod 755 "$dst"
}

if [[ "$remote_bin_sha" != "$local_script_sha" ]]; then
  echo ">> 同步守卫脚本 → $REMOTE_BIN"
  push_file "$SRC_SCRIPT" "$REMOTE_BIN"
else
  echo ">> 守卫脚本已一致，不写盘"
fi

if [[ "$remote_installer_sha" != "$local_installer_sha" ]]; then
  echo ">> 同步安装器 → $REMOTE_INSTALLER"
  push_file "$SRC_INSTALLER" "$REMOTE_INSTALLER"
else
  echo ">> 安装器已一致，不写盘"
fi

if [[ "$remote_launcher_sha" != "$local_launcher_sha" ]]; then
  echo ">> 同步启动器 → $REMOTE_LAUNCHER"
  push_file "$rendered_launcher" "$REMOTE_LAUNCHER"
else
  echo ">> 启动器已一致，不写盘"
fi

if [[ "$remote_root_sha" != "$local_root_installer_sha" ]]; then
  echo ">> 同步 root 安装器 → $REMOTE_ROOT_INSTALLER"
  push_file "$SRC_ROOT_INSTALLER" "$REMOTE_ROOT_INSTALLER"
else
  echo ">> root 安装器已一致，不写盘"
fi

echo ">> 安装/校验独立 node 运行时（非 Cellar）"
REMOTE_TARBALL_ENV=""
if [[ -n "$TARBALL" ]]; then
  [[ -f "$TARBALL" ]] || { echo "tarball 不存在: $TARBALL" >&2; exit 5; }
  staged="$REMOTE_HOME/.local/share/fleet-ops/$(basename "$TARBALL")"
  echo ">> 传送家侧备好的包 → $staged"
  scp -q "$TARBALL" "$HOST:$staged"
  REMOTE_TARBALL_ENV="$staged"
fi
# ⚠ ssh 把 argv 用空格拼成远端命令串 ⇒ **空参数会被吞掉、后续参数左移**（实测踩到：
#   --from-local 的值被当成 tarball 传了进去）⇒ 统一用非空占位符 "-" 表示"无"。
ssh -o BatchMode=yes -o ConnectTimeout=25 "$HOST" bash -s -- "$REMOTE_INSTALLER" "${REMOTE_TARBALL_ENV:--}" "${FROM_LOCAL:--}" <<'REMOTE_EOF'
set -e
if [ -n "$2" ] && [ "$2" != "-" ]; then
  FLEETOPS_NODE_TARBALL="$2" /bin/sh "$1" --apply
elif [ -n "$3" ] && [ "$3" != "-" ]; then
  /bin/sh "$1" --apply --from-local "$3"
else
  /bin/sh "$1" --apply
fi
REMOTE_EOF

if [[ "$remote_plist_sha" != "$local_plist_sha" ]]; then
  echo ">> 安装 plist → $REMOTE_PLIST"
  ssh -o BatchMode=yes -o ConnectTimeout=25 "$HOST" bash -s -- "$REMOTE_PLIST" "$LABEL" <<'REMOTE_EOF'
set -e
mkdir -p "$(dirname "$1")"
launchctl bootout "gui/$(id -u)/$2" >/dev/null 2>&1 || true
REMOTE_EOF
  scp -q "$rendered_plist" "$HOST:$REMOTE_PLIST"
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
ssh -o BatchMode=yes -o ConnectTimeout=25 "$HOST" bash -s -- "$REMOTE_BIN" "$LABEL" "$RUNTIME_NODE" <<'REMOTE_EOF'
set -e
echo "  独立 node: $("$3" --version 2>/dev/null || echo 缺失)  物理路径: $(cd "$(dirname "$3")" && pwd -P)"
echo "  软链体检:"
/bin/sh "$1" --check
echo "  软链现状:"
prefix=$(/opt/homebrew/bin/brew --prefix code-server 2>/dev/null || echo /opt/homebrew/opt/code-server)
ls -la "$prefix/libexec/lib/vscode/node"
echo "  作业状态:"
launchctl print "gui/$(id -u)/$2" 2>/dev/null | grep -E "state =|path =|runs =" | head -4
REMOTE_EOF
echo ">> 完成"
