#!/bin/bash
# deploy-tailscale-sudoers.sh — 给 Mac 节点配置最小权限 sudoers（双标签兼容）
# 覆盖两种 plist 布局：
#   com.tailscale.tailscaled  (mac-01/03/04，自定义 plist)
#   sh.brew.tailscale         (mac-02，Homebrew 官方布局)
set -uo pipefail

echo "########## 当前 sudo 权限 ##########"
sudo -n -l 2>&1 | grep -E "launchctl|\(ALL\)" | head -6

echo ""
echo "########## 检测本机 tailscale 布局 ##########"
LABELS=""
[ -f /Library/LaunchDaemons/com.tailscale.tailscaled.plist ] && LABELS="$LABELS com.tailscale.tailscaled"
[ -f /Library/LaunchDaemons/sh.brew.tailscale.plist ] && LABELS="$LABELS sh.brew.tailscale"
[ -z "$LABELS" ] && LABELS="com.tailscale.tailscaled sh.brew.tailscale"
echo "检测到标签:$LABELS"

echo ""
echo "########## 生成 sudoers 片段 ##########"
{
  echo "# fleet-tailscale-guard: 只允许守护脚本自愈 tailscaled（最小权限）"
  echo "# 不含 (ALL) ALL；只允许操作 tailscale 的 launchd 作业"
  for label in $LABELS; do
    plist="/Library/LaunchDaemons/$label.plist"
    echo "xiamingxing ALL=(root) NOPASSWD: /bin/launchctl bootstrap system $plist"
    echo "xiamingxing ALL=(root) NOPASSWD: /bin/launchctl kickstart -k system/$label"
    echo "xiamingxing ALL=(root) NOPASSWD: /bin/launchctl print system/$label"
  done
} > /tmp/tailscale-guard.sudoers
cat /tmp/tailscale-guard.sudoers

echo ""
echo "########## 语法校验 ##########"
if ! sudo visudo -c -f /tmp/tailscale-guard.sudoers; then
  echo "❌ 语法校验失败，放弃安装"
  exit 1
fi

echo ""
echo "########## 安装 ##########"
sudo install -m 0440 -o root -g wheel /tmp/tailscale-guard.sudoers /etc/sudoers.d/tailscale-guard && echo "✅ 已安装"

echo ""
echo "########## 总语法校验 ##########"
sudo visudo -c 2>&1 | tail -3

echo ""
echo "########## 验证免密生效 ##########"
for label in $LABELS; do
  echo "-- $label --"
  sudo -n /bin/launchctl print "system/$label" 2>&1 | head -3
done

echo ""
echo "-- 越权测试（应要求密码）--"
sudo -n /usr/bin/whoami 2>&1 | head -1

echo ""
echo "########## 完成 ##########"