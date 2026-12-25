#!/bin/bash
# tailscaled-boot-check.sh — 开机自检（LaunchDaemon，root 身份运行）
#
# 背景：四台 Mac 都出现过「plist 存在但 launchd 未加载作业」导致 tailscaled 掉线。
#       launchd 自身不会自动重新 bootstrap 被 bootout 的作业。
# 作用：开机后 90 秒检查 tailscaled 是否运行，未运行则强制 bootstrap + kickstart。
#       只操作 tailscale 的 launchd 作业，不改 plist 内容。
set -u

# 输出由 plist 的 StandardOutPath/StandardErrorPath 接管，脚本内不再重定向
# （重复重定向同一文件会让 launchd 报 EX_CONFIG）

echo "=== $(date -u +%Y-%m-%dT%H:%M:%SZ) boot check start ==="

# 等待网络栈就绪
sleep 90

if pgrep -x tailscaled >/dev/null 2>&1; then
  echo "tailscaled 已运行 PID=$(pgrep -x tailscaled)，无需动作"
  exit 0
fi

echo "tailscaled 未运行，尝试恢复..."

for label in com.tailscale.tailscaled sh.brew.tailscale; do
  plist="/Library/LaunchDaemons/$label.plist"
  [ -f "$plist" ] || continue

  echo "-- 处理 $label --"

  # 已加载但进程死 → kickstart；未加载 → bootstrap
  if launchctl print "system/$label" >/dev/null 2>&1; then
    echo "  作业已加载，kickstart"
    launchctl kickstart -k "system/$label" 2>&1
  else
    echo "  作业未加载，bootstrap"
    launchctl bootstrap system "$plist" 2>&1
    sleep 2
    launchctl kickstart -k "system/$label" 2>&1
  fi

  sleep 8
  if pgrep -x tailscaled >/dev/null 2>&1; then
    echo "✅ 恢复成功 PID=$(pgrep -x tailscaled)"
    exit 0
  fi
done

echo "❌ 恢复失败，需人工介入"
exit 1