#!/usr/bin/env bash
# 中枢常驻守护部署脚本 (macOS / Homebrew tailscaled 节点)
#
# 用途: 在单位/家庭常驻节点上安装并加载两个中枢守护:
#   - com.fleetops.hawkui            HawkUI-Fleet 多机运维面板 (:3000)
#   - com.fleetops.world-observatory 世界观察台 V0.1 只读驾驶舱 (:18633)
#
# 设计要点:
#   1. 幂等: 已安装则先 bootout 再 bootstrap, 重复执行不产生副作用。
#   2. 渲染模板占位符 {{REPO}}/{{HOME}}/{{GENESIS_ROOT}}/{{TAILSCALE_HOST}}。
#   3. 不覆盖既有第三方 plist; 只管理 com.fleetops.* 前缀的两个自有 Label。
#   4. 安装后现场校验: 进程在 + 端口在听 + HTTP 200, 任一不满足即非零退出。
#
# 用法:
#   tools/deploy-ops-hub-daemons.sh [--dry-run]
#
# 环境覆盖:
#   FLEET_REPO     fleet-ops 仓库根 (默认 ~/Project/fleet-ops)
#   GENESIS_ROOT   genesis 工作区根 (默认 ~/Documents/@WorldGenesis/world-genesis-v1.0)
#   TAILSCALE_HOST 该节点的 MagicDNS 名 (默认 unit-mac-03.starling-lungfish.ts.net)

set -euo pipefail

FLEET_REPO="${FLEET_REPO:-$HOME/Project/fleet-ops}"
GENESIS_ROOT="${GENESIS_ROOT:-$HOME/Documents/@WorldGenesis/world-genesis-v1.0}"
TAILSCALE_HOST="${TAILSCALE_HOST:-unit-mac-03.starling-lungfish.ts.net}"
AGENT_DIR="$HOME/Library/LaunchAgents"
LOG_DIR="$HOME/.local/state/fleet-ops"
DRY_RUN=0

[[ "${1:-}" == "--dry-run" ]] && DRY_RUN=1

render() {
  # 从 .tmpl 渲染出最终 plist; 占位符按本机实际路径替换。
  sed -e "s|{{REPO}}|$FLEET_REPO|g" \
      -e "s|{{HOME}}|$HOME|g" \
      -e "s|{{GENESIS_ROOT}}|$GENESIS_ROOT|g" \
      -e "s|{{TAILSCALE_HOST}}|$TAILSCALE_HOST|g" \
      "$1"
}

install_one() {
  local label="$1" tmpl="$2" target="$AGENT_DIR/$1.plist"
  [[ -f "$tmpl" ]] || { echo "ERROR: 缺少模板 $tmpl" >&2; return 1; }

  mkdir -p "$AGENT_DIR" "$LOG_DIR/hawkui" "$LOG_DIR/world-observatory"

  if (( DRY_RUN )); then
    echo "[dry-run] 渲染 $label -> $target"
    render "$tmpl" | plutil -lint -
    return 0
  fi

  render "$tmpl" > "$target"
  plutil -lint "$target" >/dev/null

  # 幂等重载: 先停旧实例再启新实例, 避免端口冲突残留。
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$target"
  launchctl enable "gui/$(id -u)/$label" 2>/dev/null || true
  echo "[ok] $label 已加载: $target"
}

# 停掉脱离 launchd 手工拉起的同款进程(否则守护因端口占用启动失败)。
# 按【端口占用者】定位最稳健: 命令行可能是相对路径, 模式匹配易漏。
stop_stray_by_port() {
  local port="$1"
  local pids
  pids=$(lsof -nP -iTCP:"$port" -sTCP:LISTEN -t 2>/dev/null || true)
  [[ -z "$pids" ]] && return 0
  echo "[ok] 停止占用 127.0.0.1:$port 的游离进程 (pids: $pids)"
  kill $pids 2>/dev/null || true
  sleep 2
  local alive
  alive=$(lsof -nP -iTCP:"$port" -sTCP:LISTEN -t 2>/dev/null || true)
  [[ -n "$alive" ]] && kill -9 $alive 2>/dev/null || true
  sleep 1
}

stop_stray_by_port 3000
stop_stray_by_port 18633

install_one com.fleetops.hawkui "$FLEET_REPO/launchd/com.fleetops.hawkui.plist.tmpl"
install_one com.fleetops.world-observatory "$FLEET_REPO/launchd/com.fleetops.world-observatory.plist.tmpl"

(( DRY_RUN )) && { echo "[dry-run] 结束"; exit 0; }

# ── 现场校验: 端口在听 + HTTP 200 ────────────────────────────────────────
check_port() {
  local name="$1" port="$2" host_hdr="$3"
  for _ in $(seq 1 20); do
    if lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
      local code
      code=$(curl -s -o /dev/null -w '%{http_code}' -H "Host: $host_hdr" "http://127.0.0.1:$port/" 2>/dev/null || echo 000)
      if [[ "$code" == "200" ]]; then
        echo "[ok] $name 在 127.0.0.1:$port 应答 HTTP 200"
        return 0
      fi
    fi
    sleep 1
  done
  echo "[FAIL] $name 未在 127.0.0.1:$port 正常应答" >&2
  return 1
}

check_port "HawkUI-Fleet" 3000 "127.0.0.1:3000"
check_port "World Observatory" 18633 "127.0.0.1:18633"

# ── Tailscale Serve 下发(幂等) ───────────────────────────────────────────
# 让两个中枢在 tailnet 内以 MagicDNS 名可达, 不开任何公网端口。
# Serve 配置本身持久化在 tailscaled 状态中; 此处下发用于【首次部署/漂移修复】。
TS_BIN="${TS_BIN:-/opt/homebrew/bin/tailscale}"
TS_SOCKET="${TS_SOCKET:-/var/run/tailscale.brew.sock}"

apply_serve() {
  local port="$1" target="$2"
  if [[ ! -x "$TS_BIN" ]]; then
    echo "[skip] 未找到 $TS_BIN, 跳过 serve 下发" >&2
    return 0
  fi
  "$TS_BIN" --socket="$TS_SOCKET" serve --bg --http="$port" "$target" >/dev/null 2>&1 || {
    echo "[FAIL] serve 下发失败: $port -> $target" >&2
    return 1
  }
  echo "[ok] serve 已下发: :$port -> $target"
}

apply_serve 3000 "http://127.0.0.1:3000"
apply_serve 18633 "http://127.0.0.1:18633"

echo "[done] 中枢常驻守护部署完成"
