#!/bin/bash
# 让 oMLX(:8000) 由 launchd 托管，从而重启后自动恢复。
#
# 2026-12-11 实测结论（纠正上一版脚本的误判）：
#   /var/db/com.apple.xpc.launchd/disabled.501.plist 里是
#       "com.local.work-agent.studio-omlx" => false
#   **false = 未禁用**（launchd 的语义：true 才是禁用）。
#   所以问题不是"被禁用"，而是**从未 bootstrap**：
#   当前 :8000 是手动进程 `omlx-server`(pid 308)，不受 launchd 托管，
#   重启即消失 ⇒ VIP svc:omlx-studio-01 会断。
#
# 本脚本：停手动进程 -> bootstrap system daemon -> 校验 :8000 由 launchd 拉起
#        -> 失败则回滚（重起手动进程），不把机器留在「8000 不可用」状态。
set -uo pipefail
[[ ${EUID:-$(id -u)} -eq 0 ]] || { echo "请用 sudo: sudo bash $0" >&2; exit 2; }

L=com.local.work-agent.studio-omlx
P=/Library/LaunchDaemons/$L.plist
PORT=8000
UID_OWNER=xiamingxing

say() { echo "  $*"; }
listening_pid() { lsof -nP -iTCP:$PORT -sTCP:LISTEN -t 2>/dev/null | head -1; }

echo "== 0/5 前置检查"
[ -f "$P" ] || { echo "   缺少 $P" >&2; exit 3; }
DIS=$(plutil -extract "$L" raw /var/db/com.apple.xpc.launchd/disabled.501.plist 2>/dev/null || echo "absent")
case "$DIS" in
    true)  say "disabled.501 里为 true（已禁用）→ 先启用"; launchctl enable system/$L ;;
    false) say "disabled.501 里为 false（未禁用）—— 无需改禁用状态" ;;
    *)     say "disabled.501 里无记录（默认启用）" ;;
esac

echo "== 1/5 当前占用 :$PORT 的进程"
OLD=$(listening_pid)
if [ -n "$OLD" ]; then
    say "pid=$OLD  $(ps -p "$OLD" -o comm= 2>/dev/null)"
    CHILD=$(launchctl list 2>/dev/null | awk -v p="$OLD" '$1==p {print $3}')
    [ -n "$CHILD" ] && { say "已由 launchd 托管($CHILD)，无需操作"; exit 0; }
else
    say "无进程占用 :$PORT"
fi

echo "== 2/5 停手动进程（可回滚）"
MANUAL_CMD=""
[ -n "$OLD" ] && MANUAL_CMD=$(ps -p "$OLD" -o command= 2>/dev/null)
if [ -n "$OLD" ]; then
    # 先温和 TERM；不响应就 KILL。实测 omlx-server 可能不处理 SIGTERM，
    # 上一版没有 KILL 兜底，会在"进程未退出"处直接放弃 —— 这正是本轮退出的位置。
    kill -TERM "$OLD" 2>/dev/null
    for _ in $(seq 1 20); do [ -z "$(listening_pid)" ] && break; sleep 0.5; done
    if [ -n "$(listening_pid)" ]; then
        say "SIGTERM 未生效，改用 SIGKILL"
        kill -KILL "$OLD" 2>/dev/null
        for _ in $(seq 1 20); do [ -z "$(listening_pid)" ] && break; sleep 0.5; done
    fi
    if [ -n "$(listening_pid)" ]; then
        echo "   [FAIL] pid=$OLD 仍占用 :$PORT（KILL 后亦然），放弃并保持现状" >&2
        exit 4
    fi
    say "已停止 pid=$OLD"
fi

echo "== 3/5 bootstrap daemon"
launchctl bootout system/$L 2>/dev/null
if ! OUT=$(launchctl bootstrap system "$P" 2>&1); then
    say "bootstrap 失败: $OUT"
fi

echo "== 4/5 等待 :$PORT 起来（最多 60s）"
OK=0
for _ in $(seq 1 60); do
    if [ -n "$(listening_pid)" ]; then OK=1; break; fi
    sleep 1
done

echo "== 5/5 校验与回滚"
if [ "$OK" = "1" ]; then
    NEW=$(listening_pid)
    say ":${PORT} 已监听 pid=$NEW  comm=$(ps -p "$NEW" -o comm= 2>/dev/null)"
    if launchctl print system/$L >/dev/null 2>&1; then
        say "[OK] daemon $L 已加载（重启后自动拉起）"
        say "本次无法验证重启行为；下次重启后请确认 :$PORT 仍可用"
        exit 0
    fi
    say "[WARN] 端口起来了但 launchctl print 查不到 $L，可能是偶发"
    exit 0
fi

echo "   [FAIL] :$PORT 未起来，开始回滚" >&2
launchctl bootout system/$L 2>/dev/null
LAUNCH_LOG=$(ls -t /var/log/omlx*.log /Users/$UID_OWNER/Library/Logs/*omlx* 2>/dev/null | head -1)
[ -n "$LAUNCH_LOG" ] && { echo "   最近日志 ($LAUNCH_LOG):"; tail -8 "$LAUNCH_LOG" | sed 's/^/     /'; }
if [ -n "$MANUAL_CMD" ]; then
    sudo -u "$UID_OWNER" nohup $MANUAL_CMD >/dev/null 2>&1 &
    sleep 5
    [ -n "$(listening_pid)" ] && echo "   已回滚：手动进程恢复，:$PORT 可用" >&2 || echo "   回滚后 :$PORT 仍不可用，需人工处理" >&2
fi
exit 5
