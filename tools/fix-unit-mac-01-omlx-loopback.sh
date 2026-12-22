#!/usr/bin/env bash
set -euo pipefail

# unit-mac-01 oMLX 监听与 Tailscale Service 代理修复（2026-12-22）
#
# 根因：com.local.work-agent.studio-omlx.plist 显式 --host 100.85.78.34，
#       oMLX 只监听 tailnet IP（127.0.0.1:8000 连接被拒）；而 tailscale serve
#       代理目标同为 http://100.85.78.34:8000，触发 tailscaled 代理 hairpin 超时。
# 修复：--host 0.0.0.0（兼容 fleet-gateway.conf 直连 100.85.78.34:8000）
#       + serve Proxy 改 http://127.0.0.1:8000（回环，无 hairpin）。
#
# 用法（在 unit-mac-01 上）：
#   sudo bash /path/to/fix-unit-mac-01-omlx-loopback.sh
# 幂等：已修复时跳过修改，直接校验三处应答。
# 回滚见脚本末尾输出。

PLIST="/Library/LaunchDaemons/com.local.work-agent.studio-omlx.plist"
LABEL="com.local.work-agent.studio-omlx"
BACKUP="${PLIST}.bak-20261222-loopback"
SERVICE="svc:omlx-studio-01"
TAILSCALE_BIN="${TAILSCALE_BIN:-/Users/xiamingxing/.local/bin/tailscale}"
if [[ ! -x "$TAILSCALE_BIN" ]]; then
  TAILSCALE_BIN="$(command -v tailscale)"
fi
HEALTH_PATH="/v1/models"
URLS=(
  "http://127.0.0.1:8000${HEALTH_PATH}"
  "http://100.85.78.34:8000${HEALTH_PATH}"
  "http://100.83.24.16${HEALTH_PATH}"
)

if [[ "$(id -u)" -ne 0 ]]; then
  echo "ERROR: 需 root 权限（改系统 LaunchDaemon / tailscale serve），请用 sudo bash $0" >&2
  exit 2
fi
[[ -f "$PLIST" && -x "$TAILSCALE_BIN" ]] || { echo "ERROR: 缺少 plist 或 tailscale CLI" >&2; exit 1; }

# 1. 备份（不覆盖已有备份）
if [[ ! -f "$BACKUP" ]]; then
  cp -p "$PLIST" "$BACKUP"
  echo "[ok] 备份 -> $BACKUP"
else
  echo "[skip] 备份已存在: $BACKUP"
fi

# 2. 精确修改 --host：100.85.78.34 -> 0.0.0.0（已是 0.0.0.0 则幂等）
CHANGE="$(/usr/bin/python3 - "$PLIST" "$BACKUP" <<'PY'
import plistlib, sys
path, backup = sys.argv[1], sys.argv[2]
with open(path, "rb") as fh:
    data = plistlib.load(fh)
args = data["ProgramArguments"]
i = args.index("--host")
with open(backup, "rb") as fh:
    orig_host = plistlib.load(fh)["ProgramArguments"][i + 1]
if args[i + 1] == "0.0.0.0":
    print("0")
elif args[i + 1] == orig_host and orig_host == "100.85.78.34":
    args[i + 1] = "0.0.0.0"
    with open(path, "wb") as fh:
        plistlib.dump(data, fh, fmt=plistlib.FMT_XML, sort_keys=True)
    print("1")
else:
    raise SystemExit(f"ERROR: 意外 --host={args[i+1]!r}（备份={orig_host!r}），中止以免覆盖他轨改动")
PY
)"
plutil -lint "$PLIST"

# 3. 重载系统守护（仅在 host 实际变化时，避免幂等重跑重启推理服务）
if [[ "$CHANGE" == "1" ]]; then
  launchctl bootout system "$PLIST" 2>/dev/null || true
  launchctl bootstrap system "$PLIST"
  echo "[ok] --host: 100.85.78.34 -> 0.0.0.0，重载 $LABEL"
else
  echo "[skip] --host 已是 0.0.0.0，不重启 $LABEL"
fi

# 4. 轮询本机 loopback 与 tailnet 双监听就绪（模型重载可能耗时）
ready=0
for _ in $(seq 1 30); do
  c1="$(curl -sS --noproxy '*' -o /dev/null -w '%{http_code}' --max-time 2 "${URLS[0]}" 2>/dev/null || echo 000)"
  c2="$(curl -sS --noproxy '*' -o /dev/null -w '%{http_code}' --max-time 2 "${URLS[1]}" 2>/dev/null || echo 000)"
  if [[ "$c1" == "200" || "$c1" == "401" ]] && [[ "$c2" == "200" || "$c2" == "401" ]]; then
    ready=1
    break
  fi
  sleep 2
done
if [[ "$ready" -ne 1 ]]; then
  echo "ERROR: 60s 内 oMLX 双监听未就绪（loopback=$c1 tailnet=$c2）" >&2
  exit 1
fi

# 5. serve Proxy 改 loopback（幂等）
"$TAILSCALE_BIN" serve --service="$SERVICE" --http=80 http://127.0.0.1:8000

# 6. 三处应答汇总与 VIP 校验
echo "=== 三处应答 ==="
for u in "${URLS[@]}"; do
  code="$(curl -sS --noproxy '*' -o /dev/null -w '%{http_code}' --max-time 5 "$u" 2>/dev/null || echo 000)"
  echo "$u -> $code"
  if [[ "$u" == "${URLS[2]}" && "$code" != "200" && "$code" != "401" ]]; then
    echo "ERROR: VIP 仍未就绪" >&2
    exit 1
  fi
done

cat <<'EOF'

=== 回滚 ===
sudo cp -p /Library/LaunchDaemons/com.local.work-agent.studio-omlx.plist.bak-20261222-loopback \
  /Library/LaunchDaemons/com.local.work-agent.studio-omlx.plist
sudo launchctl bootout system /Library/LaunchDaemons/com.local.work-agent.studio-omlx.plist
sudo launchctl bootstrap system /Library/LaunchDaemons/com.local.work-agent.studio-omlx.plist
sudo /Users/xiamingxing/.local/bin/tailscale serve --service=svc:omlx-studio-01 --http=80 http://100.85.78.34:8000
EOF
