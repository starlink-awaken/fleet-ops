#!/usr/bin/env bash
set -euo pipefail

# unit-mac-01 oMLX LaunchDaemon 修复脚本：
# 1. 移除指向已下线 127.0.0.1:7890 的死代理环境变量；
# 2. 将 KeepAlive 设为 True，确保异常/干净退出或断电重启后稳定拉起；
# 3. 重载系统守护并校验 100.85.78.34:8000 (/v1/models) 应答。
# 支持：--apply-plist-only <plist_path> 仅修改 plist（供单测离线验证，不执行 sudo/launchctl）。
# ⚠ 2026-12-06 订正：校验目标由旧 IP 100.74.244.58 改为 100.85.78.34（01 的当前 tailnet IP）。
#   实测依据：01 的 oMLX 精确绑在 100.85.78.34:8000（netstat LISTEN），该口 curl 返回 401（要 key ⇒ 服务在应答）。
# ⚠ 2026-12-23 订正（append-only）：plist --host 已由 100.85.78.34 改为 0.0.0.0，
#   tailscale serve 代理改走 http://127.0.0.1:8000（消除 hairpin 超时），
#   故 100.85.78.34:8000 仍可达（401），本脚本 HEALTH_URL 继续有效；
#   新修复见 tools/fix-unit-mac-01-omlx-loopback.sh 与 staging/omlx-loopback-fix-20261223.md。

PLIST="/Library/LaunchDaemons/com.local.work-agent.studio-omlx.plist"
LABEL="com.local.work-agent.studio-omlx"
HEALTH_URL="http://100.85.78.34:8000/v1/models"
BACKUP_DIR="/var/backups/fleet-ops"
APPLY_PLIST_ONLY=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --apply-plist-only)
      [[ $# -ge 2 ]] || { echo "ERROR: --apply-plist-only 需要指定 plist 路径" >&2; exit 2; }
      APPLY_PLIST_ONLY=1
      PLIST="$2"
      shift 2
      ;;
    *)
      echo "ERROR: 未知参数: $1" >&2
      exit 2
      ;;
  esac
done

if [[ ! -f "$PLIST" ]]; then
  echo "ERROR: 未找到 $PLIST" >&2
  exit 1
fi

patch_plist() {
  local target="$1"
  shift
  "$@" python3 - "$target" <<'PY'
import plistlib
import sys
from pathlib import Path

path = Path(sys.argv[1])
with path.open("rb") as fh:
    data = plistlib.load(fh)

env = dict(data.get("EnvironmentVariables") or {})
for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy", "NODE_USE_ENV_PROXY"):
    env.pop(key, None)
data["EnvironmentVariables"] = env
data["KeepAlive"] = True
data["RunAtLoad"] = True

with path.open("wb") as fh:
    plistlib.dump(data, fh, fmt=plistlib.FMT_XML, sort_keys=True)

print("Env keys retained:", sorted(env.keys()))
print("KeepAlive:", data["KeepAlive"])
PY
}

if [[ "$APPLY_PLIST_ONLY" -eq 1 ]]; then
  patch_plist "$PLIST"
  if command -v plutil >/dev/null 2>&1; then
    plutil -lint "$PLIST"
  fi
  exit 0
fi

echo ">>> 0. 获取 sudo 授权"
sudo -v

sudo mkdir -p "$BACKUP_DIR"
BACKUP="${BACKUP_DIR}/$(basename "$PLIST").bak-$(date +%Y%m%d-%H%M%S)"
echo ">>> 1. 备份当前 plist -> $BACKUP"
sudo cp -a "$PLIST" "$BACKUP"

echo ">>> 2. 清理死代理环境变量并设置 KeepAlive=True"
patch_plist "$PLIST" sudo

sudo plutil -lint "$PLIST"

echo ">>> 3. 重载 $LABEL"
sudo launchctl bootout system "$PLIST" 2>/dev/null || true
sleep 1
sudo launchctl bootstrap system "$PLIST"

echo ">>> 4. 轮询校验 $HEALTH_URL (最多 30s)"
code="000"
for _ in $(seq 1 15); do
  code=$(curl -sS --noproxy '*' -o /dev/null -w '%{http_code}' --max-time 2 "$HEALTH_URL" 2>/dev/null || echo "000")
  if [[ "$code" == "200" || "$code" == "401" ]]; then
    echo "OMLX_HEALTH_OK: $HEALTH_URL -> HTTP $code"
    exit 0
  fi
  sleep 2
done

echo "WARNING: 30s 后校验仍返回 HTTP $code，请查看 /Users/xiamingxing/Library/Logs/WorkAgent/mlx.error.log" >&2
exit 1
