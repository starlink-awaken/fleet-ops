#!/bin/bash
# 安装/更新本机日志轮转任务（com.fleetops.logrotate）。
#
# 背景：fleet:log-rotation-lan 在 unit-mac-04 / studio-01 / unit-studio-01 报 DOWN，
# 其中两台**根本没在 config/logs.toml 声明**，第三台声明了但 LaunchAgent 没装。
#
# 关键实测约束：**LaunchAgent 需要图形登录会话**。
#   unit-studio-01(unit-mac-02) 停在登录窗口（console user=root、无 Dock、无 who），
#   `launchctl bootstrap gui/$UID` 直接报 `125: Domain does not support specified action`，
#   该机 com.fleetops.* 的 LaunchAgent 数量为 0。这类机器必须用 **crontab**
#   （system cron 随 launchd 启动，不依赖 GUI 登录；unit-mac-03 一直如此）。
#
# 所以本脚本支持三种模式：
#   --mode auto    有图形会话用 LaunchAgent，否则自动改用 crontab（默认）
#   --mode agent   强制 LaunchAgent
#   --mode cron    强制 crontab
#
# 安装后现场校验：任务已登记 + 干跑一次 rotate_logs 退出码 0。
#
# 用法：
#   tools/install-logrotate-agent.sh [--dry-run] [--mode auto|agent|cron]
#
# 环境覆盖：
#   FLEET_REPO  fleet-ops 仓库根（默认脚本所在仓库）

set -euo pipefail

DRY=0
MODE=auto
while [[ $# -gt 0 ]]; do
    case "$1" in
        --dry-run) DRY=1 ;;
        --mode) MODE="${2:-auto}"; shift ;;
        --mode=*) MODE="${1#--mode=}" ;;
        *) echo "未知参数: $1" >&2; exit 2 ;;
    esac
    shift
done

REPO="${FLEET_REPO:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
HOME_DIR="${HOME}"
TPL="$REPO/launchd/com.fleetops.logrotate.plist.tmpl"
LABEL="com.fleetops.logrotate"
PLIST_DEST="$HOME_DIR/Library/LaunchAgents/$LABEL.plist"
RUNNER="$REPO/tools/run-rotate-logs.sh"
LOG="$HOME_DIR/Library/Logs/fleet-ops/logrotate.log"
MARK="# fleetops-logrotate"
CRON_LINE="40 3 * * * $RUNNER >>$LOG 2>&1 $MARK"

[[ -f "$TPL" ]] || { echo "[FAIL] 缺少模板 $TPL" >&2; exit 2; }
[[ -x "$RUNNER" ]] || { echo "[FAIL] 缺少可执行 $RUNNER" >&2; exit 3; }
mkdir -p "$(dirname "$LOG")"

# 图形会话判定：能 launchctl bootstrap gui/$UID 的前提
has_gui_session() {
    command -v launchctl >/dev/null || return 1
    local console_user
    console_user=$(stat -f %Su /dev/console 2>/dev/null || echo "")
    [[ "$console_user" == "$(id -un)" ]] || return 1
    pgrep -x Dock >/dev/null 2>&1 || return 1
    return 0
}

if [[ "$MODE" == auto ]]; then
    if has_gui_session; then MODE=agent; else MODE=cron; fi
fi

echo "== 主机 $(hostname -s) | REPO=$REPO"
echo "== 模式 $MODE$( [[ "$MODE" == cron ]] && echo '（无图形登录会话，LaunchAgent 不可用）')"
echo "== 1/4 干跑验证"
if ! OUT=$("$RUNNER" --dry-run 2>&1); then
    echo "[FAIL] run-rotate-logs.sh --dry-run 失败：$(echo "$OUT" | tail -3)" >&2
    exit 4
fi
echo "   OK：$(echo "$OUT" | tail -1)"

if (( DRY )); then
    echo "== --dry-run：不会做任何更改"
    [[ "$MODE" == agent ]] && { echo "   将写 $PLIST_DEST 并 launchctl bootstrap"; }
    [[ "$MODE" == cron  ]] && { echo "   将向 crontab 写入: $CRON_LINE"; }
    exit 0
fi

if [[ "$MODE" == agent ]]; then
    echo "== 2/4 渲染 plist"
    sed -e "s|{{REPO}}|$REPO|g" -e "s|{{HOME}}|$HOME_DIR|g" "$TPL" > /tmp/com.fleetops.logrotate.plist
    plutil -lint /tmp/com.fleetops.logrotate.plist >/dev/null
    echo "   plutil -lint 通过"

    echo "== 3/4 加载"
    mkdir -p "$(dirname "$PLIST_DEST")"
    cp /tmp/com.fleetops.logrotate.plist "$PLIST_DEST"
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    launchctl bootstrap "gui/$(id -u)" "$PLIST_DEST"

    echo "== 4/4 校验"
    launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || { echo "[FAIL] 未加载 $LABEL" >&2; exit 5; }
    echo "   已加载 $LABEL"
else
    echo "== 2/4 更新 crontab（幂等：先删同标记行）"
    TMP=$(mktemp)
    crontab -l 2>/dev/null | grep -vF "$MARK" > "$TMP" || true
    echo "$CRON_LINE" >> "$TMP"
    crontab "$TMP"
    rm -f "$TMP"
    echo "   已登记"

    echo "== 3/4 校验"
    _crontab_dump=$(crontab -l 2>/dev/null || true)
    grep -qF "$MARK" <<<"$_crontab_dump" || { echo "[FAIL] crontab 未写入" >&2; exit 5; }
    echo "   crontab 含 $(grep -cF "$MARK" <<<"$_crontab_dump") 条"

    echo "== 4/4 立即跑一次（等价 RunAtLoad）"
    if "$RUNNER" >>"$LOG" 2>&1; then echo "   首跑 OK"; else echo "   [WARN] 首跑非零退出，见 $LOG"; fi
fi

echo
echo "完成。每天 03:40 自动执行；日志 $LOG"
