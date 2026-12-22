#!/usr/bin/env bash
set -euo pipefail

# macOS Homebrew tailscaled LaunchDaemon 控制面代理注入脚本：
# 1. Pre-flight 验证控制面代理连通 controlplane.tailscale.com；
# 2. 备份 plist 至 /var/backups/fleet-ops/，注入 HTTP(S)_PROXY/ALL_PROXY 与 NO_PROXY；
# 3. 验证 plutil -lint 并通过 bootout/bootstrap 安全重载（SIGHUP 免疫）；
# 4. 自动识别 plist 中的 --socket= 参数，轮询确认 Online=True 且 Health=[]。
# 支持：--apply-plist-only <plist_path> 离线仅修改 plist（供单测使用）。

DEFAULT_PROXY_URL="http://192.168.77.10:17890"
# ⚠⚠⚥ NO_PROXY 里**不许**出现自建 DERP 端点(2026-12-10 实测, 台账 §0.61):
#   站点 WAN 断(5G CPE 未驻网)⇒⇒ 直连必失败 ⇒⇒ tailscaled 只有借**救援代理**才够得到
#   我们的中国中继(§0.60 §二 修的就是这件事: 代理白名单第三层「舰队自建 DERP」)。
#   ⇒⇒ 那些端点一旦写进 NO_PROXY, tailscaled 就会**绕过**代理去直连它们
#   ⇒⇒ 直连必败 ⇒⇒ 站点又退回公共 DERP(实测落到 sfo)⇒⇒ 与对端不同中继 ⇒⇒ 数据面不通
#   ⇒⇒ 也就是说: 这一行会把 §0.60 刚修好的东西**打回原形**。
#   ⇒⇒ 所以 NO_PROXY 覆盖**本地/局域网/tailnet 地址**、MagicDNS 域与控制面域名; DERP 一律走代理。
#   ⚠ CIDR 写法在这里是安全的: tailscaled 是 Go 写的, net/http 的代理规则**支持** CIDR。
# Tailscale control traffic must bypass the rescue proxy: tailscaled's proxy
# DialPlan can mis-handle this HTTP proxy while direct 443 is reachable.
# DERP endpoints remain proxied by design; do not add them here.
NO_PROXY_VAL="localhost,127.0.0.1,::1,192.168.0.0/16,10.0.0.0/8,100.64.0.0/10,.local,.ts.net,controlplane.tailscale.com,login.tailscale.com"
# 可用环境变量覆盖(便于测试与非常规安装路径):
#   FLEETOPS_BACKUP_DIR      备份目录(默认 /var/backups/fleet-ops)
#   FLEETOPS_TAILSCALE_BIN   tailscale 客户端路径(默认 /opt/homebrew/bin/tailscale)
#   FLEETOPS_BOOTSTRAP_SETTLE_SECONDS   bootout 后等 launchd 清理窗口的秒数(默认 6)
#   FLEETOPS_BOOTSTRAP_RETRY_DELAY_SECONDS  EIO 5 重试间隔秒数(默认 10)
BACKUP_DIR="${FLEETOPS_BACKUP_DIR:-/var/backups/fleet-ops}"
BOOTSTRAP_SETTLE_SECONDS="${FLEETOPS_BOOTSTRAP_SETTLE_SECONDS:-6}"
BOOTSTRAP_RETRY_DELAY_SECONDS="${FLEETOPS_BOOTSTRAP_RETRY_DELAY_SECONDS:-10}"

PLIST=""
APPLY_PLIST_ONLY=0
PROXY_URL=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --plist)
      [[ $# -ge 2 ]] || { echo "ERROR: --plist 需要指定路径" >&2; exit 2; }
      PLIST="$2"
      shift 2
      ;;
    --apply-plist-only)
      [[ $# -ge 2 ]] || { echo "ERROR: --apply-plist-only 需要指定路径" >&2; exit 2; }
      APPLY_PLIST_ONLY=1
      PLIST="$2"
      shift 2
      ;;
    -h|--help)
      echo "用法: $0 [--plist <path>] [--apply-plist-only <path>] [proxy_url]"
      exit 0
      ;;
    -*)
      echo "ERROR: 未知选项: $1" >&2
      exit 2
      ;;
    *)
      PROXY_URL="$1"
      shift
      ;;
  esac
done

PROXY_URL="${PROXY_URL:-$DEFAULT_PROXY_URL}"

if [[ -z "$PLIST" ]]; then
  for candidate in /Library/LaunchDaemons/sh.brew.tailscale.plist /Library/LaunchDaemons/com.tailscale.tailscaled.plist; do
    if [[ -f "$candidate" ]]; then
      PLIST="$candidate"
      break
    fi
  done
fi

if [[ -z "$PLIST" || ! -f "$PLIST" ]]; then
  echo "ERROR: 未找到 tailscaled LaunchDaemon plist (${PLIST:-auto-detect})" >&2
  exit 1
fi

patch_plist() {
  local target="$1"
  local proxy="$2"
  local no_proxy="$3"
  shift 3
  "$@" python3 - "$target" "$proxy" "$no_proxy" <<'PY'
import plistlib
import sys
from pathlib import Path

path = Path(sys.argv[1])
proxy = sys.argv[2]
no_proxy = sys.argv[3]

with path.open("rb") as fh:
    data = plistlib.load(fh)

env = dict(data.get("EnvironmentVariables") or {})
for key in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
    env[key] = proxy
env["NO_PROXY"] = no_proxy
env["no_proxy"] = no_proxy
data["EnvironmentVariables"] = env

with path.open("wb") as fh:
    plistlib.dump(data, fh, fmt=plistlib.FMT_XML, sort_keys=True)

print("Patched plist:", path)
print("Env keys:", sorted(env.keys()))
PY
}

extract_socket_arg() {
  python3 - "$1" <<'PY'
import plistlib
import sys
from pathlib import Path

with Path(sys.argv[1]).open("rb") as fh:
    data = plistlib.load(fh)

args = data.get("ProgramArguments") or []
for i, arg in enumerate(args):
    if isinstance(arg, str) and arg.startswith("--socket="):
        print(arg)
        sys.exit(0)
    if arg == "--socket" and i + 1 < len(args):
        print(f"--socket={args[i + 1]}")
        sys.exit(0)
PY
}

if [[ "$APPLY_PLIST_ONLY" -eq 1 ]]; then
  patch_plist "$PLIST" "$PROXY_URL" "$NO_PROXY_VAL"
  if command -v plutil >/dev/null 2>&1; then
    plutil -lint "$PLIST"
  fi
  exit 0
fi

echo ">>> 0. 预检代理连通性: $PROXY_URL -> https://controlplane.tailscale.com/"
http_code=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 5 -x "$PROXY_URL" https://controlplane.tailscale.com/ || echo "000")
if [[ ! "$http_code" =~ ^[23][0-9][0-9]$ ]]; then
  echo "ERROR: 控制面代理预检失败 (HTTP=$http_code via $PROXY_URL)，中止修改" >&2
  exit 1
fi
echo "Pre-flight OK: HTTP=$http_code"

echo ">>> 1. 获取 sudo 授权并备份 plist"
sudo -v
sudo mkdir -p "$BACKUP_DIR"
BACKUP="${BACKUP_DIR}/$(basename "$PLIST").bak-$(date +%Y%m%d-%H%M%S)"
sudo cp -a "$PLIST" "$BACKUP"
echo "Backup: $BACKUP"

echo ">>> 2. 注入代理环境变量并校验 plist"
patch_plist "$PLIST" "$PROXY_URL" "$NO_PROXY_VAL" sudo
sudo plutil -lint "$PLIST"

SOCKET_ARG="$(extract_socket_arg "$PLIST" || true)"
TAILSCALE_BIN="${FLEETOPS_TAILSCALE_BIN:-/opt/homebrew/bin/tailscale}"
if [[ ! -x "$TAILSCALE_BIN" ]]; then
  TAILSCALE_BIN="$(command -v tailscale)"
fi

echo ">>> 3. 安全重载 LaunchDaemon ($PLIST)"
trap '' HUP
sudo launchctl bootout system "$PLIST" 2>/dev/null || true
# launchd 对已 bootout 的作业有 5 秒清理窗口(control-01 实测原:
# "scheduling cleanup in 5 sec after sending Terminated")。窗口内同名 bootstrap 会返回 EIO 5,
# 因此这里必须等过窗口再 bootstrap —— 原来的 sleep 1 太短, 是 EIO 5 的直接诱因之一。
sleep "$BOOTSTRAP_SETTLE_SECONDS"
# EIO 5 属罕见瞬态(竞态): control-01 已两次受控复现均未触发, 定位停在"罕见瞬态"而非已归因根因。
# 按同款策略做有界重试(覆盖 launchd 清理窗口与 30 秒 throttle 窗口), 并在重试耗尽时
# 自动回滚到注入前的备份 plist —— 避免 tailscaled 停在"已 bootout 但没起来"的失联态。
bootstrap_ok=0
attempt=1
while [[ "$attempt" -le 4 ]]; do
  rc=0
  sudo launchctl bootstrap system "$PLIST" || rc=$?
  if [[ "$rc" -eq 0 ]]; then
    bootstrap_ok=1
    echo "bootstrap OK (attempt $attempt)"
    break
  fi
  echo "bootstrap attempt $attempt failed rc=$rc"
  if [[ "$rc" -ne 5 ]]; then
    break
  fi
  attempt=$((attempt + 1))
  sleep "$BOOTSTRAP_RETRY_DELAY_SECONDS"
done
if [[ "$bootstrap_ok" -ne 1 ]]; then
  echo "ERROR: launchctl bootstrap 重试耗尽, 回滚到注入前备份并恢复 tailscaled" >&2
  if [[ -n "$BACKUP" && -f "$BACKUP" ]]; then
    sudo cp -a "$BACKUP" "$PLIST"
    sudo plutil -lint "$PLIST" || true
    sleep "$BOOTSTRAP_SETTLE_SECONDS"
    sudo launchctl bootstrap system "$PLIST" || true
    echo "已尝试用备份恢复 tailscaled(见上方输出)" >&2
  fi
  exit 1
fi

echo ">>> 4. 轮询校验 Tailscale 在线状态 (最多 30s)"
for _ in $(seq 1 15); do
  if [[ -n "$SOCKET_ARG" ]]; then
    raw="$("$TAILSCALE_BIN" "$SOCKET_ARG" status --json 2>/dev/null || true)"
  else
    raw="$("$TAILSCALE_BIN" status --json 2>/dev/null || true)"
  fi
  if [[ -n "$raw" ]]; then
    readout=$(python3 -c 'import sys, json
d = json.load(sys.stdin)
s = d.get("Self") or {}
online = bool(s.get("Online"))
relay = s.get("Relay") or ""
health = d.get("Health") or []
print(f"Online={online} Relay={relay} Health={health}")
sys.exit(0 if (online and len(health) == 0) else 1)' <<<"$raw" 2>/dev/null || true)
    if [[ -n "$readout" ]]; then
      echo "$readout"
      if echo "$readout" | grep -q "Online=True" && echo "$readout" | grep -q "Health=\[\]"; then
        exit 0
      fi
    fi
  fi
  sleep 2
done

echo "WARNING: 30s 后 Tailscale 尚未同时满足 Online=True 且 Health=[]，请检查日志" >&2
exit 1
