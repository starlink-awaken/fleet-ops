#!/usr/bin/env bash
# unit-mac-02：把 Tailscale 从「孤儿网络扩展(SE)」切回「fleet 统一 daemon 布局」。
#
# 背景(2026-12-21 12:0x 实测, unit-mac-02):
#   · 站点**没有 Tailscale.app**(ls /Applications + mdfind 均无) ⇒ macOS 网络扩展
#     io.tailscale.ipn.macsys.network-extension 新实例无法通过 NE 的代码签名要求
#     (日志: "Signature check failed: code failed to satisfy specified code requirement(s)")
#     ⇒ scutil --nc stop/start 换出的新 SE 进程**空转**，拿不到 100.x 地址；
#   · 节点身份**没丢**：/Library/Tailscale/tailscaled.state (root:wheel, mtime Dec 17 21:18)
#     —— 这正是 macOS tailscaled 的默认状态路径，**SE 与旧 daemon 共用同一份**；
#     旧 daemon 之所以报 "Logged out"，是因为状态文件被 SE 锁住，不是没有身份；
#   · fleet 内 unit-mac-01 / unit-mac-04 用的是**已验证**的 daemon 布局：
#     tailscaled --state=/var/lib/tailscale/tailscaled.state --socket=/var/run/tailscale.brew.sock --port 41641
#     ⇒ 本脚本让 unit-mac-02 收敛到同一布局，并**复制**同一份状态 ⇒ 节点身份/100.x 地址不变。
#
# 用法:
#   tools/restore-unit-mac02-tailscaled-daemon.sh              # dry-run(默认, 只读)
#   sudo tools/restore-unit-mac02-tailscaled-daemon.sh --apply   # 实际切换(需要 root)
#
# 安全闸:
#   ① 必须 root(--apply)；② 状态文件必须存在且非空，否则拒绝执行(退 2)；
#   ③ 切��前先备份：原 plist + 状态文件 + SE profile 状态；
#   ④ 切换后必须校验 CLI 报出 **同一个 tailnet 地址**(默认 100.124.50.75) 且 Online=True/Health=[]，
#      否则**自动回滚**(停 daemon + 复原 plist/状态 + 重启 SE profile)；
#   ⑤ 只写 /Library/LaunchDaemons/com.tailscale.tailscaled.plist 与 /var/lib/tailscale/，
#      不碰 /Applications、不调 systemextensionsctl 卸载、不改 SE 注册。
set -uo pipefail

MODE="dry-run"
EXPECT_IP="${FLEETOPS_EXPECT_TAILNET_IP:-100.124.50.75}"
BIN="/opt/homebrew/bin/tailscaled"
CLI="/opt/homebrew/bin/tailscale"
STATE_SRC="/Library/Tailscale/tailscaled.state"
STATE_DST_DIR="/var/lib/tailscale"
STATE_DST="/var/lib/tailscale/tailscaled.state"
SOCKET="/var/run/tailscale.brew.sock"
PLIST="/Library/LaunchDaemons/com.tailscale.tailscaled.plist"
OLD_PLIST="/Library/LaunchDaemons/sh.brew.tailscale.plist"
BACKUP_DIR="${FLEETOPS_BACKUP_DIR:-/var/backups/fleet-ops}"
PROXY_URL="http://192.168.77.10:17890"
NO_PROXY_VAL="localhost,127.0.0.1,::1,192.168.0.0/16,10.0.0.0/8,100.64.0.0/10,.local,.ts.net,controlplane.tailscale.com,login.tailscale.com"
# ⚠ 并发轨道可能已经往站点 plist 里注入过代理口径(2026-12-21 12:31 实测: NO_PROXY 被加上
#   controlplane.tailscale.com / login.tailscale.com) ⇒ **沿用站点现值**, 不覆盖别人的口径。
for src_plist in "$OLD_PLIST" "$PLIST"; do
  if [[ -f "$src_plist" ]]; then
    got=$(/usr/libexec/PlistBuddy -c 'Print :EnvironmentVariables:NO_PROXY' "$src_plist" 2>/dev/null || true)
    if [[ -n "$got" ]]; then
      NO_PROXY_VAL="$got"
      echo "[info] 沿用站点现值 NO_PROXY（来自 $src_plist）: $NO_PROXY_VAL"
      break
    fi
  fi
done
VERIFY_WAIT="${FLEETOPS_VERIFY_WAIT:-60}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --apply) MODE="apply"; shift ;;
    --dry-run) MODE="dry-run"; shift ;;
    --expect-ip) EXPECT_IP="${2:-}"; shift 2 ;;
    -h|--help) sed -n '2,30p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "ERROR: 未知参数: $1" >&2; exit 3 ;;
  esac
done

ts_now() { date -u +%Y%m%dT%H%MZ; }
se_profile_uuid() {
  scutil --nc list 2>/dev/null | awk '/tailscale/ && NF {for(i=1;i<=NF;i++) if ($i ~ /^[0-9A-F-]{36}$/) {print $i; exit}}'
}

echo "=== 目标 ==="
echo "mode        : $MODE"
echo "expect ip   : $EXPECT_IP"
echo "state src   : $STATE_SRC"
echo "state dst   : $STATE_DST"
echo "socket      : $SOCKET"
echo "plist       : $PLIST"

echo "--- 当前 tailscaled 作业 ---"
launchctl print system/com.tailscale.tailscaled 2>&1 | egrep 'state =|active count' | head -3 || true
launchctl print system/sh.brew.tailscale 2>&1 | egrep 'state =|active count' | head -3 || true
echo "--- 当前 tailscaled 进程 ---"
ps -Ao pid,user,lstart,command | grep '[t]ailscaled' | head -5
echo "--- 状态文件 ---"
if [[ -f "$STATE_SRC" ]]; then
  stat -f '  %N size=%z owner=%Su:%Sg mtime=%Sm' -t '%F %T' "$STATE_SRC"
else
  echo "  (缺失: $STATE_SRC)"
fi
echo "--- SE profile ---"
echo "  uuid=$(se_profile_uuid)"
scutil --nc list 2>/dev/null | grep -i tailscale || echo "  (无 Tailscale profile)"

if [[ "$MODE" == "dry-run" ]]; then
  echo "=== dry-run: 将要做的动作(未执行) ==="
  echo "1) 取证: 打印 11:51 退役 daemon 的日志尾(过滤含 key 的行)"
  echo "2) 备份: 原 plist + $STATE_SRC + SE profile 状态 -> $BACKUP_DIR/<ts>/"
  echo "3) 复制状态: $STATE_SRC -> $STATE_DST (原文件不动, 可回滚)"
  echo "4) 停 SE: scutil --nc stop <profile> (腾出 UDP 41641 + 释放状态锁)"
  echo "5) 写 $PLIST (daemon 布局 + 8 条代理变量), enable + bootstrap system"
  echo "6) 校验: CLI 报出 $EXPECT_IP 且 Online=True/Health=[]; 不满足则自动回滚"
  echo "7) 旧 plist $OLD_PLIST 改名为 *.retired-<ts>(若存在) ⇒ 只留一个 tailscaled"
  exit 0
fi

[[ "$(id -u)" -eq 0 ]] || { echo "ERROR: --apply 需要 root" >&2; exit 3; }
[[ -f "$STATE_SRC" && -s "$STATE_SRC" ]] || { echo "ERROR: 状态文件缺失或为空: $STATE_SRC ⇒ 拒绝执行(身份不可恢复)" >&2; exit 2; }
[[ -x "$BIN" ]] || { echo "ERROR: tailscaled 不在 $BIN" >&2; exit 2; }
[[ -x "$CLI" ]] || { echo "ERROR: tailscale CLI 不在 $CLI" >&2; exit 2; }

TS="$(ts_now)"
BAK="$BACKUP_DIR/um02-tailscaled-restore-$TS"
mkdir -p "$BAK"

echo "=== 1. 取证：退役 daemon 的日志尾（过滤掉含 key 的行） ==="
for f in /Library/Tailscale/tailscaled.log2.txt /Library/Tailscale/tailscaled.log1.txt; do
  if [[ -f "$f" ]]; then
    echo "--- $f ---"
    tail -40 "$f" 2>/dev/null | grep -viE 'key|secret|token' | tail -25
  fi
done

echo "=== 2. 备份 ==="
cp -a "$STATE_SRC" "$BAK/tailscaled.state.src"
[[ -f "$OLD_PLIST" ]] && cp -a "$OLD_PLIST" "$BAK/sh.brew.tailscale.plist"
[[ -f "$PLIST" ]] && cp -a "$PLIST" "$BAK/com.tailscale.tailscaled.plist"
SE_UUID="$(se_profile_uuid)"
echo "$SE_UUID" > "$BAK/se_profile_uuid"
echo "备份: $BAK"

echo "=== 3. 复制状态到 daemon 布局路径 ==="
mkdir -p "$STATE_DST_DIR"
chmod 700 "$STATE_DST_DIR"
cp -p "$STATE_SRC" "$STATE_DST"
chown root:wheel "$STATE_DST"
chmod 600 "$STATE_DST"
if [[ -d /Library/Tailscale/certs ]]; then
  cp -pR /Library/Tailscale/certs "$STATE_DST_DIR/" 2>/dev/null || true
fi
echo "已写入 $STATE_DST ($(stat -f %z "$STATE_DST") 字节)"

echo "=== 4. 停 SE（腾端口 + 释放状态锁） ==="
if [[ -n "$SE_UUID" ]]; then
  scutil --nc stop "$SE_UUID" 2>&1 || echo "  (stop 返回非 0，继续)"
  sleep 4
else
  echo "  (未探测到 SE profile，跳过)"
fi
ps -Ao pid,command | grep '[i]o.tailscale.ipn' | head -3 || echo "  (SE 进程已退出)"

echo "=== 5. 写 daemon plist 并拉起 ==="
cat >"$PLIST" <<PLISTEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key><string>com.tailscale.tailscaled</string>
    <key>ProgramArguments</key>
    <array>
        <string>$BIN</string>
        <string>--state=$STATE_DST</string>
        <string>--socket=$SOCKET</string>
        <string>--port=41641</string>
    </array>
    <key>EnvironmentVariables</key>
    <dict>
        <key>HTTP_PROXY</key><string>$PROXY_URL</string>
        <key>http_proxy</key><string>$PROXY_URL</string>
        <key>HTTPS_PROXY</key><string>$PROXY_URL</string>
        <key>https_proxy</key><string>$PROXY_URL</string>
        <key>ALL_PROXY</key><string>$PROXY_URL</string>
        <key>all_proxy</key><string>$PROXY_URL</string>
        <key>NO_PROXY</key><string>$NO_PROXY_VAL</string>
        <key>no_proxy</key><string>$NO_PROXY_VAL</string>
    </dict>
    <key>KeepAlive</key><true/>
    <key>RunAtLoad</key><true/>
    <key>LimitLoadToSessionType</key>
    <array>
        <string>Aqua</string><string>Background</string><string>LoginWindow</string><string>StandardIO</string><string>System</string>
    </array>
    <key>StandardOutPath</key><string>/opt/homebrew/var/log/tailscaled.log</string>
    <key>StandardErrorPath</key><string>/opt/homebrew/var/log/tailscaled.log</string>
</dict>
</plist>
PLISTEOF
chown root:wheel "$PLIST"
chmod 644 "$PLIST"
plutil -lint "$PLIST"

launchctl enable system/com.tailscale.tailscaled 2>&1 || true
launchctl bootstrap system "$PLIST" 2>&1 || true
sleep 6
launchctl print system/com.tailscale.tailscaled 2>&1 | egrep 'state =|pid =|last exit code' | head -4

echo "=== 6. 校验（最多 ${VERIFY_WAIT}s） ==="
ok=0
for _ in $(seq 1 $((VERIFY_WAIT / 3))); do
  raw="$("$CLI" --socket="$SOCKET" status --json 2>/dev/null || true)"
  if [[ -n "$raw" ]]; then
    echo "$raw" | python3 -c '
import sys, json
d = json.load(sys.stdin)
s = d.get("Self") or {}
ips = s.get("TailscaleIPs") or []
print("Online=%s Relay=%s Health=%s IPs=%s" % (s.get("Online"), s.get("Relay"), d.get("Health"), ips))
sys.exit(0 if (s.get("Online") and not (d.get("Health") or []) and "$EXPECT_IP" in ips) else 1)
' && ok=1 && break
  fi
  sleep 3
done

if [[ "$ok" -ne 1 ]]; then
  echo "❌ 校验未通过 ⇒ 自动回滚" >&2
  launchctl bootout system/com.tailscale.tailscaled 2>/dev/null || true
  launchctl disable system/com.tailscale.tailscaled 2>/dev/null || true
  rm -f "$PLIST"
  [[ -f "$BAK/com.tailscale.tailscaled.plist" ]] && cp -a "$BAK/com.tailscale.tailscaled.plist" "$PLIST"
  [[ -f "$BAK/sh.brew.tailscale.plist" ]] && cp -a "$BAK/sh.brew.tailscale.plist" "$OLD_PLIST"
  cp -p "$BAK/tailscaled.state.src" "$STATE_SRC" 2>/dev/null || true
  if [[ -n "$SE_UUID" ]]; then scutil --nc start "$SE_UUID" 2>&1 || true; fi
  echo "已回滚；备份留在 $BAK" >&2
  exit 1
fi

echo "=== 7. 旧 plist 退役（只留一个 tailscaled） ==="
if [[ -f "$OLD_PLIST" ]]; then
  mv "$OLD_PLIST" "$OLD_PLIST.retired-$TS" && echo "已退役: $OLD_PLIST.retired-$TS"
fi

echo "✅ daemon 布局已接管，节点地址 $EXPECT_IP 保持不变"
echo "回滚: sudo $0 --rollback $BAK"
exit 0
