#!/usr/bin/env bash
# fix-mac-tailscaled-plist.sh — 清除 macOS com.tailscale.tailscaled.plist 中的代理环境变量
#
# 背景：2026-12-31 实测 studio-01（unit-mac-01）的 /Library/LaunchDaemons/com.tailscale.tailscaled.plist
# 在 EnvironmentVariables 写死了 http_proxy/HTTPS_PROXY 等指向 192.168.77.10:17890（已失效代理）。
# 脚本做：备份 plist → 用 plistlib 删除代理键（不动其它键）→ launchctl 重载 → 90s 健康验收，失败自动回滚。
# 用法（macOS）：
#   sudo bash fix-mac-tailscaled-plist.sh
#   sudo bash fix-mac-tailscaled-plist.sh --rollback /var/backups/tailscale-mac-direct-XXXX
# 跨平台安全测试（不碰 launchd，不改系统目录）：
#   bash fix-mac-tailscaled-plist.sh --dry-run --plist /tmp/test.plist --backup-dir /tmp/bak1
#   bash fix-mac-tailscaled-plist.sh --rollback /tmp/bak1 --plist /tmp/test.plist --dry-run
set -u -o pipefail

LABEL="com.tailscale.tailscaled"
PLIST="/Library/LaunchDaemons/com.tailscale.tailscaled.plist"
DRY_RUN=0
ROLLBACK_DIR=""
BACKUP_DIR_OVERRIDE=""

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --plist) PLIST="${2:-}"; shift 2 ;;
    --backup-dir) BACKUP_DIR_OVERRIDE="${2:-}"; shift 2 ;;
    --label) LABEL="${2:-}"; shift 2 ;;
    --rollback) ROLLBACK_DIR="${2:-}"; shift 2 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

reload_launchd() {
  if [ "$DRY_RUN" = "1" ]; then return 0; fi
  launchctl bootout "system/$LABEL" >/dev/null 2>&1 || true
  launchctl bootstrap system "$PLIST"
}

if [ -n "$ROLLBACK_DIR" ]; then
  [ -f "$ROLLBACK_DIR/plist.orig" ] || { echo "缺少备份 $ROLLBACK_DIR/plist.orig" >&2; exit 1; }
  cp -p "$ROLLBACK_DIR/plist.orig" "$PLIST"
  python3 - "$PLIST" <<'PY'
import plistlib, sys
with open(sys.argv[1], "rb") as f:
    plistlib.load(f)
PY
  reload_launchd
  echo "已回滚 plist 至 $ROLLBACK_DIR/plist.orig"
  exit 0
fi

if [ "$DRY_RUN" != "1" ] && [ "$(id -u)" -ne 0 ]; then
  echo "非 dry-run 需 root 执行（sudo）" >&2; exit 2
fi
[ -f "$PLIST" ] || { echo "plist 不存在: $PLIST" >&2; exit 1; }

if [ -n "$BACKUP_DIR_OVERRIDE" ]; then
  BAK="$BACKUP_DIR_OVERRIDE"
else
  BAK="/var/backups/tailscale-mac-direct-$(date -u +%Y%m%dT%H%M%SZ)"
fi
mkdir -p "$BAK"
cp -p "$PLIST" "$BAK/plist.orig"

python3 - "$PLIST" <<'PY'
import plistlib, sys
path = sys.argv[1]
with open(path, "rb") as f:
    doc = plistlib.load(f)
env = doc.get("EnvironmentVariables") or {}
proxy_keys = [k for k in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY",
                          "all_proxy", "ALL_PROXY", "no_proxy", "NO_PROXY") if k in env]
for k in proxy_keys:
    env.pop(k, None)
if env:
    doc["EnvironmentVariables"] = env
else:
    doc.pop("EnvironmentVariables", None)
with open(path, "wb") as f:
    plistlib.dump(doc, f)
print("removed proxy keys:", proxy_keys)
PY

if ! python3 - "$PLIST" <<'PY'
import plistlib, sys
with open(sys.argv[1], "rb") as f:
    plistlib.load(f)
PY
then
  cp -p "$BAK/plist.orig" "$PLIST"
  echo "plist 校验失败，已回滚"
  exit 1
fi

if [ "$DRY_RUN" = "1" ]; then
  echo "DRY-RUN OK（未执行 launchctl）；备份: $BAK/plist.orig"
  exit 0
fi

reload_launchd

echo "== 验收（最长 90 秒，连续 3 次 Online=True 且 Health=[]）=="
cons=0
start=$(date +%s)
while [ $(( $(date +%s) - start )) -lt 90 ]; do
  out=$(python3 - "$PLIST" <<'PY'
import json, plistlib, subprocess, sys
with open(sys.argv[1], "rb") as f:
    doc = plistlib.load(f)
args = doc.get("ProgramArguments") or []
sock = None
for i, a in enumerate(args):
    if a.startswith("--socket="):
        sock = a.split("=", 1)[1]
    elif a == "--socket" and i + 1 < len(args):
        sock = args[i + 1]
cmd = ["tailscale"]
if sock:
    cmd += ["--socket", sock]
cmd += ["status", "--json"]
try:
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=8)
    d = json.loads(p.stdout or "{}")
    s = d.get("Self", {})
    h = d.get("Health") or []
    ok = bool(s.get("Online")) and not h
    print(f"{1 if ok else 0} Online={s.get('Online')} Health={h} Socket={sock}")
except Exception as exc:
    print(f"0 err={type(exc).__name__}")
PY
  )
  if [[ "$out" == 1* ]]; then cons=$((cons + 1)); else cons=0; fi
  echo "[$cons] $out"
  if [ "$cons" -ge 3 ]; then
    echo "RESULT: PASS"
    echo "回滚命令: sudo bash $0 --rollback $BAK --plist $PLIST"
    exit 0
  fi
  sleep 10
done

echo "!! 验收失败，自动回滚 plist"
bash "$0" --rollback "$BAK" --plist "$PLIST"
exit 1
