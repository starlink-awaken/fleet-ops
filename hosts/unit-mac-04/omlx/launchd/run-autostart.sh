#!/bin/sh
# oMLX 按需自启代理(:9000)的真实启动脚本。
#
# 为什么要有这个"中转站": macOS 的 TCC「可移除卷」限制 —— launchd 直接派生的进程
# 能 ls /Volumes/Model(元数据), 但【读不了盘上文件的内容, 也执行不了盘上的程序】
# (实测 2026-12-05: /bin/sh: /Volumes/Model/omlx/bin/omlx-guard: Operation not permitted;
#  同样的 head -c 读 models.json 也是 Operation not permitted)。
# 而经 sshd 派生的进程不受此限(同机实测: ssh 会话里能读能跑)。
# ⇒ launchd 的作业只负责"经 localhost ssh 把真实进程拉起来", 真实进程活在 sshd 的上下文里。
#
# 调用方式: 由 sshd 以 forced command 调起(见 ~/.ssh/authorized_keys 的 omlx-localhost-* 条目),
#           forced command 里的参数会被忽略, 只跑本脚本。
OMLX_ROOT="${OMLX_ROOT:-/Volumes/Model/omlx}"

# 外接盘没挂载就安静退出(0): launchd 的 KeepAlive{SuccessfulExit=false} 不会当成崩溃,
# 盘回来后由 plist 的 WatchPaths 重新触发。
if [ ! -d "$OMLX_ROOT" ]; then
  echo "[run-autostart] $OMLX_ROOT 未挂载, 静默退出"
  exit 0
fi

# 清掉上一轮遗留(端口被占会让新进程起不来; launchd 重启时尤其容易撞上)
oldpid="$(lsof -nP -iTCP:9000 -sTCP:LISTEN -t 2>/dev/null | head -1)"
if [ -n "$oldpid" ]; then
  echo "[run-autostart] 清理残留 :9000 进程 pid=$oldpid"
  kill "$oldpid" 2>/dev/null || true
  sleep 1
fi

# ⚠ 孤儿自检 —— launchd 的 bootout 只杀作业的 ssh 客户端, 而本脚本是 sshd 以
#   forced command 派生的 ⇒ 客户端一死, 本进程被 re-parent 到 pid 1 并继续跑。
#   本脚本有"清残留"能自愈(会把旧代理杀掉再起新的), 但那时旧代理跑的是旧代码 ⇒
#   先退场, 让 launchd 用新代码重拉。
ppid="$(ps -o ppid= -p $$ 2>/dev/null | tr -d ' ')"
if [ "$ppid" = "1" ]; then
  echo "[run-autostart] 已是孤儿(父进程=1, ssh 会话已断) —— 退出, 让 launchd 重拉"
  exit 0
fi

echo "[run-autostart] 启动 :9000 按需自启代理"
exec "$OMLX_ROOT/bin/omlx-python-shim.sh" "$OMLX_ROOT/bin/omlx-autostart"
