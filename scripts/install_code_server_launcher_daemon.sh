#!/bin/bash
# install_code_server_launcher_daemon.sh —— 把 code-server 的**系统域** LaunchDaemon 改为
# 经 code-server-launcher.sh 启动（⇒ 服务解释器用**非 Cellar** 的独立 node 运行时）。
#
# ⚠ 需要 root：/Library/LaunchDaemons/ 属 root ⇒ 属主须在本机执行一次。
#   用法:
#     scripts/install_code_server_launcher_daemon.sh --check     # 只读体检（**不需要 root**）
#     sudo scripts/install_code_server_launcher_daemon.sh --apply # 落地（需要 root）
#   ⚠ 家目录**不用再传**：脚本从守护进程 plist 的 UserName 自动推出（sudo 会把 $HOME
#     变成 /var/root，不能靠 $HOME）; 需要覆盖时用 --home <目录>。
#
# 安全设计（fail-closed）:
#   1) 先**验证**启动器与独立 node 都可用（试跑 launcher --version），再动 plist;
#   2) 动之前备份 plist（带时间戳）⇒ 可回滚;
#   3) 只改 ProgramArguments.0（该数组长度恒为 1），其余字段逐字节不动;
#   4) plutil -lint 必须通过;
#   5) 改完 bootout + bootstrap，**验证服务真的起来了**（进程 argv + /healthz）;
#   6) 任一步失败 ⇒ 自动回滚备份并重新 bootstrap ⇒ 不留半改状态。
set -euo pipefail

MODE=check
HOME_DIR=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --check) MODE=check; shift ;;
    --apply) MODE=apply; shift ;;
    --home) HOME_DIR="${2:-}"; shift 2 ;;
    -h|--help) sed -n "2,20p" "$0"; exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

# ⚠ PLIST/LABEL 可注入 ⇒ 契约测试能 hermetic 跑（不必真改系统域）。
PLIST="${FLEETOPS_CS_DAEMON_PLIST:-/Library/LaunchDaemons/com.local.code-server.plist}"
LABEL="${FLEETOPS_CS_DAEMON_LABEL:-com.local.code-server}"
CLI_BIN="${FLEETOPS_CODE_SERVER_BIN:-/opt/homebrew/bin/code-server}"

[[ -f "$PLIST" ]] || { echo "ERROR 找不到 $PLIST" >&2; exit 4; }

# 家目录: 优先 --home；否则从 plist 的 UserName 推（/Users/<name>）。
if [[ -z "$HOME_DIR" ]]; then
  _u="$(/usr/libexec/PlistBuddy -c "Print :UserName" "$PLIST" 2>/dev/null || true)"
  if [[ -n "$_u" && -d "/Users/${_u}" ]]; then
    HOME_DIR="/Users/${_u}"
    echo "家目录自动推导: ${HOME_DIR}（来自 plist 的 UserName=${_u}）"
  fi
fi
[[ -n "$HOME_DIR" && -d "$HOME_DIR" ]] || { echo "无法确定家目录（可显式给 --home）" >&2; exit 2; }

LAUNCHER="${HOME_DIR}/.local/bin/code-server-launcher.sh"
RUNTIME_NODE="${HOME_DIR}/.local/share/fleet-ops/runtime/node/bin/node"

echo "== 当前状态 =="
echo "  plist:     ${PLIST}"
echo "  launcher:  ${LAUNCHER}"
echo "  独立 node: ${RUNTIME_NODE}"
echo "  当前 ProgramArguments: $(/usr/libexec/PlistBuddy -c "Print :ProgramArguments" "$PLIST" 2>/dev/null | tr "\n" " ")"
if [[ -x "$RUNTIME_NODE" ]]; then
  echo "  独立 node 版本: $("$RUNTIME_NODE" --version 2>/dev/null || echo 读取失败)"
else
  echo "  ⚠ 独立 node 尚未安装（launcher 会退回 CLI 自带解释器）"
fi

cur_arg="$(/usr/libexec/PlistBuddy -c "Print :ProgramArguments:0" "$PLIST" 2>/dev/null || true)"
if [[ "$cur_arg" == *code-server-launcher* ]]; then
  echo "OK 已切到 launcher"
  if [[ "$MODE" == apply ]]; then exit 0; fi
  exit 0
fi

if [[ "$MODE" == check ]]; then
  echo "DRIFT 仍指向 CLI 本体（解释器在 Cellar 内）⇒ 需 sudo 执行 --apply"
  exit 1
fi

[[ "$(id -u)" == "0" ]] || { echo "需要 root（改 /Library/LaunchDaemons）" >&2; exit 3; }

echo "== 落盘前验证 =="
[[ -x "$LAUNCHER" ]] || { echo "ERROR 启动器不可执行: ${LAUNCHER}" >&2; exit 5; }
[[ -x "$CLI_BIN" ]] || { echo "ERROR 找不到 CLI: ${CLI_BIN}" >&2; exit 5; }
if [[ -x "$RUNTIME_NODE" ]]; then
  "$LAUNCHER" --version >/dev/null 2>&1 || { echo "ERROR launcher 试跑失败" >&2; exit 6; }
  echo "  launcher 试跑 OK（独立 node 生效）"
else
  echo "  ⚠ 无独立 node，launcher 将退回 CLI 自带解释器（仍可启动）"
fi

echo "== 将要改动 =="
echo "  $PLIST 的 ProgramArguments.0: ${cur_arg}  ⇒  ${LAUNCHER}"
echo "  （其余字段逐字节不动；改前自动备份；失败自动回滚）"

TS=$(date -u +%Y%m%dT%H%MZ)
BAK="${PLIST}.bak-${TS}"
echo "== 备份 =="
cp -p "$PLIST" "$BAK"
echo "  ${BAK}"

rollback() {
  echo "!! 回滚: ${BAK}" >&2
  cp -p "$BAK" "$PLIST"
  launchctl bootout "system/${LABEL}" >/dev/null 2>&1 || true
  launchctl bootstrap system "$PLIST" >/dev/null 2>&1 || true
}

echo "== 改 ProgramArguments =="
/usr/libexec/PlistBuddy -c "Set :ProgramArguments:0 ${LAUNCHER}" "$PLIST"
plutil -lint "$PLIST" >/dev/null || { rollback; echo "ERROR plist 语法错误，已回滚" >&2; exit 7; }
echo "  现为: $(/usr/libexec/PlistBuddy -c "Print :ProgramArguments" "$PLIST" | tr "\n" " ")"

echo "== 重载守护进程 =="
launchctl bootout "system/${LABEL}" >/dev/null 2>&1 || true
sleep 1
if ! launchctl bootstrap system "$PLIST"; then
  rollback
  echo "ERROR bootstrap 失败，已回滚" >&2
  exit 8
fi

echo "== 验证 =="
sleep 4
if ! pgrep -f "code-server-launcher.sh" >/dev/null 2>&1; then
  rollback
  echo "ERROR 启动器没起来，已回滚" >&2
  exit 9
fi
echo "  进程: $(pgrep -af code-server-launcher.sh | head -2)"
if ! curl -fsS --max-time 10 -o /dev/null http://127.0.0.1:3000/healthz; then
  rollback
  echo "ERROR /healthz 不通，已回滚" >&2
  exit 10
fi
echo "  /healthz OK"
echo ">> 完成（备份: ${BAK}）"
