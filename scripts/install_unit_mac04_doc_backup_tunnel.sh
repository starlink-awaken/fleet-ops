#!/usr/bin/env bash
# install_unit_mac04_doc_backup_tunnel.sh —— 在 unit-mac-04 上把 doc-backup 隧道
# 从用户域 LaunchAgent 迁到系统域 LaunchDaemon（开机无人登录即自启）。
#
# 需要 root（mac-04 上 xiamingxing 的 sudo 需密码，没有免密规则）：
#   ssh -t unit-mac-04 "sudo bash /tmp/install_unit_mac04_doc_backup_tunnel.sh"
#
# 前置：/tmp/com.fleetops.doc-backup-tunnel.daemon.plist（由
#   hosts/unit-mac-04/launchd-daemon/com.fleetops.doc-backup-tunnel.plist.tmpl
#   渲染 __USER__ / __HOME__ 得到）。
set -euo pipefail

LABEL="com.fleetops.doc-backup-tunnel"
U="xiamingxing"
UID_NUM="$(id -u "$U")"
STAGED="/tmp/${LABEL}.daemon.plist"
DAEMON_DST="/Library/LaunchDaemons/${LABEL}.plist"
AGENT_PLIST="/Users/${U}/Library/LaunchAgents/${LABEL}.plist"

[ "$(id -u)" -eq 0 ] || { echo "必须以 root 运行（sudo）" >&2; exit 2; }
[ -f "$STAGED" ] || { echo "缺少渲染后的 plist: $STAGED" >&2; exit 2; }

echo "== 1. 校验 plist =="
plutil -lint "$STAGED"

echo "== 2. 安装到 /Library/LaunchDaemons =="
install -o root -g wheel -m 644 "$STAGED" "$DAEMON_DST"
ls -l "$DAEMON_DST"

echo "== 3. 卸载用户域 LaunchAgent（释放 18500）=="
launchctl bootout "gui/${UID_NUM}/${LABEL}" 2>/dev/null || true
if [ -f "$AGENT_PLIST" ]; then
    mv "$AGENT_PLIST" "${AGENT_PLIST}.retired-daemon-migration-20261217"
fi

echo "== 4. 加载系统域 LaunchDaemon =="
launchctl bootout "system/${LABEL}" 2>/dev/null || true
sleep 1
launchctl bootstrap system "$DAEMON_DST"

echo "== 5. 验证 =="
sleep 2
launchctl print "system/${LABEL}" 2>&1 | grep -E "state =|pid =|last exit" | head -3 || true
lsof -nP -iTCP:18500 -sTCP:LISTEN | tail -1 || true
curl -s -o /dev/null -w "local18500=%{http_code}\n" --noproxy "*" --max-time 8 http://127.0.0.1:18500/ || true
echo "== done =="
