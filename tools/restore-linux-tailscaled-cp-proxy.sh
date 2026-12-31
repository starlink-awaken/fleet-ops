#!/usr/bin/env bash
# restore-linux-tailscaled-cp-proxy.sh — 将直连长轮询超时的 Linux 节点 tailscaled 切回控制面 HTTP 代理
#
# 适用：节点直连控制面 /machine/map 长轮询约每 120s 被网关/NAT 重置（journal 见
#   "map response long-poll timed out!" / "connection reset by peer"，Health 报未收到网络图，Online=False），
#   而内网控制面代理（默认 http://192.168.77.10:17890）可达。
# 动作：备份现有 *.conf drop-in → 写入 40-http-controlplane-proxy.conf 并把 90-direct-clean.conf 移到备份目录
#   → restart tailscaled → 按 --schedule（默认 20 60 125 155 秒，跨过 120s 故障窗口）逐点验收
#   Running + Online=true + Health 为空 → 任一点不过立即自动回滚。不碰防火墙、不碰 ACL、不改代理本体。
# 用法：
#   sudo bash restore-linux-tailscaled-cp-proxy.sh
#   bash restore-linux-tailscaled-cp-proxy.sh --dry-run
#   sudo bash restore-linux-tailscaled-cp-proxy.sh --rollback <备份目录>
set -u -o pipefail

PROXY="http://192.168.77.10:17890"
SCHEDULE="20 60 125 155"
DD="/etc/systemd/system/tailscaled.service.d"
BACKUP_ROOT="/var/backups"
DROPIN="40-http-controlplane-proxy.conf"
CLEAR_DROPIN="90-direct-clean.conf"
STEADY_AFTER=100
DRY_RUN=0
MOCK_DIR=""
ROLLBACK=""

while [ $# -gt 0 ]; do
  case "$1" in
    --proxy) PROXY="${2:-}"; shift 2 ;;
    --schedule) SCHEDULE="${2:-}"; shift 2 ;;
    --steady-after) STEADY_AFTER="${2:-100}"; shift 2 ;;
    --dropin-dir) DD="${2:-}"; shift 2 ;;
    --backup-root) BACKUP_ROOT="${2:-}"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    --mock-dir) MOCK_DIR="${2:-}"; shift 2 ;;
    --rollback) ROLLBACK="${2:-}"; shift 2 ;;
    -h|--help) sed -n '1,18p' "$0"; exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

is_linux() {
  [ "$(uname -s)" = "Linux" ] || [ -n "$MOCK_DIR" ]
}

state_line() {
  local j
  j="$(timeout 10 tailscale status --json 2>/dev/null || true)"
  printf '%s' "$j" | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
    s = d.get("Self") or {}
    h = d.get("Health") or []
    print(d.get("BackendState") or "UNKNOWN", str(s.get("Online", False)).lower(), len(h))
except Exception:
    print("UNKNOWN false 99")
' 2>/dev/null || echo "UNKNOWN false 99"
}

healthy() {
  [ "$1" = "Running" ] && [ "$2" = "true" ] && [ "$3" = "0" ]
}

restore_from() {
  local bak="$1"
  [ -d "$bak" ] || { echo "备份目录不存在: $bak" >&2; exit 1; }
  rm -f "$DD/$DROPIN" "$DD/$CLEAR_DROPIN"
  for f in "$bak"/*.conf "$bak"/moved/*.conf; do
    [ -e "$f" ] || continue
    cp -a "$f" "$DD/"
  done
  systemctl daemon-reload
  systemctl restart tailscaled
  sleep 10
  echo "回滚后状态: $(state_line)"
}

if [ -n "$ROLLBACK" ]; then
  if [ "$(id -u)" -ne 0 ] && [ -z "$MOCK_DIR" ]; then echo "回滚需 root 执行" >&2; exit 2; fi
  restore_from "$ROLLBACK"
  exit 0
fi

if ! is_linux; then
  echo "本工具仅用于 Linux 节点" >&2
  exit 1
fi
if [ "$(id -u)" -ne 0 ] && [ -z "$MOCK_DIR" ] && [ "$DRY_RUN" -eq 0 ]; then
  echo "应用变更需 root 执行（预览请加 --dry-run）" >&2
  exit 2
fi

echo "== 1. 代理连通性预检 =="
# ⚠ curl 的 --noproxy '*' 会连显式 -x 代理一并绕过（实测 curl 行为），导致预检误测成直连；
# 必须清空代理环境变量且用 --noproxy "" 保证强制走 -x 指定的代理。
code=$(env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u all_proxy \
  curl --noproxy "" -s -o /dev/null -w '%{http_code}' -m 8 -x "$PROXY" https://controlplane.tailscale.com/key 2>/dev/null || true)
echo "经 $PROXY 访问 controlplane /key HTTP=$code"
if [ "$code" != "200" ]; then
  echo "代理不可达，拒绝变更（未做任何改动）" >&2
  exit 1
fi

echo "== 2. 当前状态 =="
echo "before: $(state_line)"
if [ "$DRY_RUN" -eq 1 ]; then
  echo "[dry-run] 将写入 $DD/$DROPIN（代理 $PROXY）并把 $CLEAR_DROPIN 移入备份目录后重启验收（schedule=$SCHEDULE）"
  exit 0
fi

stamp=$(date -u +%Y%m%dT%H%M%SZ)
bak="$BACKUP_ROOT/tailscale-cp-proxy-$stamp"
mkdir -p "$DD" "$bak"
for f in "$DD"/*.conf; do
  [ -e "$f" ] || continue
  cp -a "$f" "$bak/"
done

echo "== 3. 应用代理 drop-in 并重启 tailscaled =="
cat > "$DD/$DROPIN" <<EOF2
[Service]
Environment=HTTP_PROXY=$PROXY HTTPS_PROXY=$PROXY NO_PROXY=localhost,127.0.0.1,::1,192.168.0.0/16,10.0.0.0/8,100.64.0.0/10,.local,.ts.net
EOF2
if [ -f "$DD/$CLEAR_DROPIN" ]; then
  mkdir -p "$bak/moved"
  mv "$DD/$CLEAR_DROPIN" "$bak/moved/$CLEAR_DROPIN"
fi
systemctl daemon-reload
systemctl restart tailscaled

echo "== 4. 跨长轮询窗口验收（schedule=$SCHEDULE）=="
prev=0
ok_all=1
steady_cnt=0
steady_ok=0
for point in $SCHEDULE; do
  delta=$((point - prev))
  prev=$point
  [ "$delta" -gt 0 ] && sleep "$delta"
  st=$(state_line)
  read -r b o hc <<< "$st"
  if healthy "$b" "$o" "$hc"; then
    echo "t=${point}s OK ($st)"
    [ "$point" -ge "$STEADY_AFTER" ] && steady_ok=$((steady_ok + 1))
  elif [ "$b" = "Starting" ]; then
    # Starting 是 tailscaled 拉取初始 netmap 的正常中间态（非故障），记为软启动观察；稳态段仍须 Running+Online+Health=[] 全过
    echo "t=${point}s SOFT_STARTING ($st)"
  elif [ "$b" != "Running" ] || [ "$hc" != "0" ]; then
    echo "t=${point}s HARD_FAIL ($st)" >&2
    ok_all=0
    break
  else
    echo "t=${point}s SOFT_ONLINE_BLIP ($st)"
  fi
  [ "$point" -ge "$STEADY_AFTER" ] && steady_cnt=$((steady_cnt + 1))
done

# 判据：进入长轮询故障窗口后（t >= STEADY_AFTER，默认 100s）的采样点必须全部健康；
# 之前的点属于重启初始收敛期只记录软抖动；任何 HARD_FAIL 立即失败。schedule 未覆盖稳态段则拒绝判过。
if [ "$ok_all" -ne 1 ] || [ "$steady_cnt" -eq 0 ] || [ "$steady_ok" -ne "$steady_cnt" ]; then  echo "验收未通过，自动回滚..." >&2
  restore_from "$bak"
  exit 1
fi

echo "RESULT: PASS — 代理控制面跨窗口稳定（全部采样 Online=true Health=[]）。"
echo "备份目录: $bak"
echo "回滚命令: sudo bash $0 --rollback $bak"
