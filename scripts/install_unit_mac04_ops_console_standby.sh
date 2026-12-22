#!/bin/bash
# install_unit_mac04_ops_console_standby.sh
#
# 在 unit-mac-04 上安装 / 卸载 **ops-console 备用实例**（18634，绑 tailnet IP）。
#
# 为什么需要（2026-12-22 创造者决定）：
#   网关 upstream ops_console_be 需要一个**活着的**备用后端 ⇒ unit-mac-04 重新提供 18634。
#   2026-12-21 实测该机六端口全无监听 ⇒ 那时挂 backup 只是"有备用"的错觉。
#
# 与 2026-12-18 de-mac 记录的关系（别混淆）：
#   那条记录针对**旧实例**（label com.fleetops.ops-console，plist 已改名 .retired-...），
#   旧实例保持退役；本脚本装的是**新角色**，label = com.fleetops.ops-console-standby。
#
# 为什么装用户域而不是系统域：
#   该机 sudo 需要密码（无免密授权）⇒ 写不了 /Library/LaunchDaemons；
#   该机无图形登录会话 ⇒ 没有 gui/<uid> 域，只有 user/<uid> 域。
#
# 用法（在 unit-mac-04 上执行）：
#   bash install_unit_mac04_ops_console_standby.sh --template /tmp/com.fleetops.ops-console-standby.plist.tmpl
#   bash install_unit_mac04_ops_console_standby.sh --uninstall
#
# ⚠⚠ 本脚本装的是**用户域**（~/Library/LaunchAgents + launchctl bootstrap user/<uid>）。
# 该机（0 个 console 登录会话）**实测**：非交互 SSH 下 bootstrap user/<uid> 报 EIO 5，
# 且用户域作业在无登录会话时**不加载** ⇒ ⇒ 本脚本**不是无头运行路径**，
# 只作「有会话时的安装/回滚参考」。无头运行靠 crontab + 本仓监督脚本
# （见 hosts/unit-mac-04/standby/README.md）。
# 系统域安装（需 root）请按该 README 的「升级路径」章节手写命令。
#
# 幂等：重复执行只重渲染 + 重载，不会产生第二份 plist。
set -euo pipefail

LABEL="com.fleetops.ops-console-standby"
PORT="18634"
BIND_IP="100.106.3.109"
TS_BIN="/opt/homebrew/bin/tailscale"
TS_SOCK="/var/run/tailscale.brew.sock"
REPO_REL="Project/fleet-ops"

TEMPLATE=""
UNINSTALL=0

while [ $# -gt 0 ]; do
  case "$1" in
    --template)
      TEMPLATE="$2"
      shift 2
      ;;
    --uninstall)
      UNINSTALL=1
      shift
      ;;
    -h|--help)
      grep -n "^#" "$0" | head -25
      exit 0
      ;;
    *)
      echo "未知参数: $1" >&2
      exit 2
      ;;
  esac
done

AGENTS_DIR="$HOME/Library/LaunchAgents"
TARGET="$AGENTS_DIR/$LABEL.plist"
DOMAIN="user/$(id -u)"
LOGS="$HOME/Library/Logs"

healthz() {
  curl -s -o /dev/null -m 5 -w '%{http_code}' "http://$BIND_IP:$PORT/healthz" 2>/dev/null || echo 000
}

listeners() {
  lsof -nP -iTCP:"$PORT" -sTCP:LISTEN 2>/dev/null | tail -n +2 | wc -l | tr -d ' '
}

if [ "$UNINSTALL" = "1" ]; then
  echo "== 卸载 ops-console standby =="
  launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
  if [ -f "$TARGET" ]; then
    mv "$TARGET" "$TARGET.disabled-$(date -u +%Y%m%dT%H%M%SZ)"
    echo "  plist 已停用: $TARGET.disabled-<ts>"
  else
    echo "  plist 本就不存在"
  fi
  sleep 2
  echo "  $PORT 监听数: $(listeners)"
  exit 0
fi

if [ -z "$TEMPLATE" ]; then
  echo "必须用 --template 指定模板路径" >&2
  exit 2
fi
if [ ! -f "$TEMPLATE" ]; then
  echo "模板不存在: $TEMPLATE" >&2
  exit 2
fi

APP="$HOME/$REPO_REL/tools/ops_console.py"
if [ ! -f "$APP" ]; then
  echo "应用不存在: $APP（该机仓库副本缺失）" >&2
  exit 2
fi

CURRENT_IP="$("$TS_BIN" --socket="$TS_SOCK" ip -4 2>/dev/null | head -1 | tr -d ' ')"
if [ -z "$CURRENT_IP" ]; then
  echo "⚠ 读不到本机 tailnet IP（$TS_BIN --socket=$TS_SOCK ip -4 失败）" >&2
  exit 2
fi
if [ "$CURRENT_IP" != "$BIND_IP" ]; then
  echo "⚠ IP 漂移：本机 tailnet IP = $CURRENT_IP，模板绑定的是 $BIND_IP" >&2
  echo "   ⇒ 先改模板与 tools/gateway_failover.py 的 STB，再装。" >&2
  exit 2
fi

mkdir -p "$AGENTS_DIR" "$LOGS"

RENDERED="$(mktemp)"
sed -e "s|__HOME__|$HOME|g" \
    -e "s|__USER__|$(id -un)|g" \
    -e "s|__GROUP__|$(id -gn)|g" \
    "$TEMPLATE" > "$RENDERED"

# 用户域安装 ⇒ 剥掉系统域专用的 UserName/GroupName
# （launchd 在用户域自行决定运行身份；不剥可能直接拒收该 plist）。
/usr/bin/python3 - "$RENDERED" <<'PYEOF'
import plistlib
import sys

path = sys.argv[1]
with open(path, "rb") as fh:
    data = plistlib.load(fh)
for key in ("UserName", "GroupName"):
    data.pop(key, None)
with open(path, "wb") as fh:
    plistlib.dump(data, fh)
PYEOF

if [ -f "$TARGET" ] && ! cmp -s "$RENDERED" "$TARGET"; then
  cp "$TARGET" "$TARGET.bak-$(date -u +%Y%m%dT%H%M%SZ)"
  echo "  旧 plist 已备份"
fi
cp "$RENDERED" "$TARGET"
chmod 644 "$TARGET"
echo "  plist 已写入: $TARGET"

launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
launchctl bootstrap "$DOMAIN" "$TARGET"
launchctl enable "$DOMAIN/$LABEL" 2>/dev/null || true
launchctl kickstart -k "$DOMAIN/$LABEL" 2>/dev/null || true

echo "  等待 healthz ..."
code="000"
i=0
while [ "$i" -lt 15 ]; do
  i=$((i + 1))
  code="$(healthz)"
  if [ "$code" = "200" ]; then
    echo "  ✓ healthz 200（第 $i 次探测，$(date -u +%FT%TZ)）"
    echo "  ✓ $BIND_IP:$PORT 监听数 = $(listeners)"
    exit 0
  fi
  sleep 2
done

echo "  ⚠ 30s 内 healthz 未 200（最后一次 $code，$(date -u +%FT%TZ)）" >&2
echo "--- launchctl 状态 ---" >&2
launchctl print "$DOMAIN/$LABEL" 2>&1 | head -20 >&2 || true
echo "--- 错误日志尾部 ---" >&2
tail -20 "$LOGS/ops-console-standby-error.log" 2>/dev/null >&2 || true
exit 1
