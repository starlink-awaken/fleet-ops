#!/bin/sh
# 把 launchd/<label>.plist.tmpl 渲染到 ~/Library/LaunchAgents 并加载(幂等)。
#   install_agent.sh cycle            hub 上:周期采集/告警
#   install_agent.sh sync             非 hub:从 hub 拉状态给本机 SwiftBar 用
#   install_agent.sh <name> --uninstall
set -eu

REPO=$(cd "$(dirname "$0")/.." && pwd)
name="${1:?用法: install_agent.sh cycle|sync [--uninstall]}"
label="com.fleetops.$name"
tmpl="$REPO/launchd/$label.plist.tmpl"
dest="$HOME/Library/LaunchAgents/$label.plist"
uid=$(id -u)

if [ "${2:-}" = "--uninstall" ]; then
  launchctl bootout "gui/$uid/$label" 2>/dev/null || true
  rm -f "$dest"
  echo "已卸载 $label"
  exit 0
fi

[ -r "$tmpl" ] || { echo "找不到模板 $tmpl" >&2; exit 2; }
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs/fleet-ops"
sed -e "s|{{REPO}}|$REPO|g" -e "s|{{HOME}}|$HOME|g" "$tmpl" > "$dest.tmp"
plutil -lint "$dest.tmp" >/dev/null
mv "$dest.tmp" "$dest"
launchctl bootout "gui/$uid/$label" 2>/dev/null || true
launchctl bootstrap "gui/$uid" "$dest"
launchctl print "gui/$uid/$label" | grep -E "^\s*(state|runs|last exit)" || true
echo "已安装 $label"
