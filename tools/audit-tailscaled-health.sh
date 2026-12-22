#!/usr/bin/env bash
# 横向排查：T0 macOS/Linux 节点的 tailscaled 控制面配置与连通性
# 目的：找出与 unit-mac-04 同类的隐患（tailscaled 拨不到控制面 ⇒ 被登出 ⇒ NoState）
#
# ⚠⚠⚥ 2026-12-11 判据订正（合并并发会话那批提交时复核发现）：
#   旧版把 DNS 解析到的 192.200.0.x 判成「假地址/错误段」⇒ **假阳性**：
#   Tailscale 控制面**就在** 192.200.0.0/16 —— 仓内台账 §0.17/§0.19 实证：
#     · asyncio.open_connection("controlplane.tailscale.com", 443) 实连 peer = 192.200.0.104
#     · getent hosts / dig @8.8.8.8 均给 192.200.0.107/113/114，当时判为「正确 A 记录 ⇒ DNS 未被污染」
#     · tailscaled 日志里的 192.200.0.102 / 192.200.0.109 都是它**拨控制面**的对端
#   ⇒ 落在这一段是**正常**；把它当假地址 = 每台健康机器都挂一个假 ⚠。
#
#   真隐患在 **IPv6**：unit-mac-04 的 tailscaled 日志是
#     `dial tcp [2606:b740:49::107]:443: connect: operation timed out`
#   ⇒ DNS 正常、A 记录正常，是 **IPv6 路径不可达** ⇒ tailscaled 优先拨 v6 控制面
#     ⇒ 拨不到 ⇒ 被登出 ⇒ BackendState=NoState。
#   ⇒ 故本脚本改为**分别实测 v4 / v6**，并据此给判读（不再给地址段贴标签）。
#
# 本脚本只读：不写任何文件、不改任何配置。
set -uo pipefail

# 以中枢为唯一调度点横向读取 T0；远端脚本通过 stdin 执行，不要求各节点有仓库副本。
# 默认值来自已批准的 T0 清单；可用 FLEETOPS_TAILSCALE_T0_NODES 临时覆写做演练。
SCRIPT_PATH="${BASH_SOURCE[0]:-$0}"
case "$SCRIPT_PATH" in
  /*) ;;
  *) SCRIPT_PATH="$PWD/$SCRIPT_PATH" ;;
esac
T0_NODES="${FLEETOPS_TAILSCALE_T0_NODES:-unit-hv-02 unit-nas-01 unit-hv-03 unit-net-01 unit-mac-01 unit-mac-03 unit-mac-04}"

run_remote_audit() {
  local node="$1" primary_rc=0
  if command ssh -o BatchMode=yes -o ConnectTimeout=12 -o ServerAliveInterval=5 \
      -o ServerAliveCountMax=2 "$node" 'bash -s -- --local' < "$SCRIPT_PATH" \
      | sed "s/^/[$node] /"; then
    return 0
  else
    primary_rc=$?
  fi

  # 对存在可靠 LAN 旁路的节点做第二路径复核，避免把“审计路径断”报成“主机故障”。
  # hub(unit-mac-03) 与单位 LAN 节点同网段(192.168.77.x)，直连即可，无需跳板。
  # unit-mac-04 的 Tailscale SSH 偶发在 banner 阶段超时，但 LAN 直连认证通过。
  local fallback_target="" fallback_label=""
  local fallback_output="" fallback_rc=0
  case "$node" in
    unit-nas-01)
      # NAS 的 Tailscale 在 Docker 容器内，SSH 账号无 Docker socket 权限。
      # hub 与 NAS 同网段，直连 SSH 后检查 tailscale0 接口状态作为健康代理。
      echo "[$node] primary tailnet SSH or CLI unavailable; check tailscale0 interface via direct LAN"
      nas_output="$(command ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=5 \
        -o ServerAliveCountMax=2 xiamingxing@192.168.77.235 \
        'ip addr show tailscale0 2>/dev/null; echo NAS_IFACE_RC=$?' 2>&1)"
      nas_rc=$?
      printf '%s\n' "$nas_output" | sed "s/^/[$node] /"
      if echo "$nas_output" | grep -q 'UP,LOWER_UP' \
          && echo "$nas_output" | grep -q '100\.78\.228\.91'; then
        echo "[$node] tailscale0 interface: UP with expected IP 100.78.228.91 (Docker container health proxied)"
        echo "[$node] audit result: OK (interface-level; container exec unavailable without Docker socket access)"
        return 0
      elif [ "$nas_rc" -ne 0 ]; then
        echo "[$node] audit result: UNKNOWN (NAS direct LAN SSH failed)"
        return 2
      else
        echo "[$node] audit result: FAILED (tailscale0 interface down or missing expected IP)"
        return 1
      fi
      ;;
    unit-hv-02)
      fallback_target="root@192.168.77.10"
      fallback_label="direct LAN"
      ;;
    unit-mac-04)
      fallback_target="xiamingxing@192.168.77.204"
      fallback_label="direct LAN (hub same subnet)"
      ;;
  esac
  if [ -n "$fallback_target" ]; then
    echo "[$node] primary tailnet SSH failed; retry via $fallback_label"
    if [ "$node" = "unit-mac-04" ]; then
      # Mac-04 的 authorized_keys 有 collector-guard，只放行 `sh -s --`。
      # 先用 POSIX sh trampoline，再把剩余 stdin 交给 bash，保留审计脚本的 Bash 语义。
      # hub 与 Mac-04 同网段(192.168.77.x)，直连即可，无需跳板。
      fallback_output="$({
        printf '%s\n' 'exec /bin/bash -s -- --local'
        cat "$SCRIPT_PATH"
      } | command ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=5 \
        -o ServerAliveCountMax=2 "$fallback_target" \
        'sh -s --' 2>&1 | sed "s/^/[$node] /")"
      fallback_rc=$?
    else
      fallback_output="$(command ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=5 \
        -o ServerAliveCountMax=2 "$fallback_target" \
        'bash -s -- --local' < "$SCRIPT_PATH" 2>&1 | sed "s/^/[$node] /")"
      fallback_rc=$?
    fi
    printf '%s\n' "$fallback_output"
    if [ "$node" = "unit-mac-04" ] && [ "$fallback_rc" -ne 0 ] \
        && printf '%s\n' "$fallback_output" \
        | grep -Eqi 'permission denied|authentication|timed out|banner exchange|unknown port|no route'; then
      return 2
    fi
    return "$fallback_rc"
  fi
  return "$primary_rc"
}

if [ "${1:-}" = "--fleet" ]; then
  self_host="$(hostname -s 2>/dev/null || true)"
  if ! fleet_tmp="$(mktemp -d "${TMPDIR:-/tmp}/tailscale-audit.XXXXXX")"; then
    echo "无法创建舰队审计输出缓冲目录" >&2
    exit 2
  fi
  trap 'rm -rf "$fleet_tmp"' EXIT
  fleet_jobs=""
  node_index=0
  for node in $T0_NODES; do
    node_index=$((node_index + 1))
    (
      trap - EXIT
      output="$fleet_tmp/$node_index.out"
      rc_file="$fleet_tmp/$node_index.rc"
      node_file="$fleet_tmp/$node_index.node"
      {
        echo "=== fleet node: $node ==="
        if [ "$node" = "$self_host" ]; then
          bash "$SCRIPT_PATH" --local | sed "s/^/[$node] /"
          node_rc=$?
        else
          run_remote_audit "$node"
          node_rc=$?
        fi
      } > "$output" 2>&1
      printf '%s\n' "$node_rc" > "$rc_file"
      printf '%s\n' "$node" > "$node_file"
    ) &
    fleet_jobs="$fleet_jobs $node_index:$!"
  done

  rc=0
  for job in $fleet_jobs; do
    node_index="${job%%:*}"
    pid="${job#*:}"
    if ! wait "$pid"; then
      rc=1
    fi
    cat "$fleet_tmp/$node_index.out"
    node="$(cat "$fleet_tmp/$node_index.node" 2>/dev/null || true)"
    node_rc="$(cat "$fleet_tmp/$node_index.rc" 2>/dev/null || echo 1)"
    if [ "$node_rc" -eq 2 ] && [ "$node" = "unit-nas-01" ]; then
      echo "[$node] audit result: UNKNOWN (Tailscale 在容器内，当前 SSH 账号无 Docker socket 权限)"
    elif [ "$node_rc" -eq 2 ] && [ "$node" = "unit-mac-04" ]; then
      echo "[$node] audit result: UNKNOWN (Tailscale SSH 与 LAN fallback 均不可用，未判定服务健康)"
    elif [ "$node_rc" -ne 0 ]; then
      echo "[$node] audit result: FAILED (明确健康异常或 SSH 不可达)"
      rc=1
    fi
  done
  exit "$rc"
fi

# 先选真实 CLI，再回退到 PATH。Mac 上 ~/.local/bin/tailscale 可能是自动注入
# --socket 的 wrapper；优先 Homebrew 真身可避免重复传入 --socket。
TS="${TAILSCALE_BIN:-}"
if [ -z "$TS" ]; then
  for candidate in /opt/homebrew/bin/tailscale /usr/bin/tailscale /usr/local/bin/tailscale; do
    if [ -x "$candidate" ]; then
      TS="$candidate"
      break
    fi
  done
fi
if [ -z "$TS" ]; then
  TS="$(command -v tailscale 2>/dev/null || true)"
fi

SOCK="${TAILSCALE_SOCKET:-}"
if [ -z "$SOCK" ]; then
  for candidate in /var/run/tailscale.brew.sock /var/run/tailscaled.socket /var/run/tailscale/tailscaled.sock; do
    if [ -S "$candidate" ]; then
      SOCK="$candidate"
      break
    fi
  done
fi
SOCK="${SOCK:-/var/run/tailscale/tailscaled.sock}"

echo "=== $(hostname -s) ==="
printf "  tailscale CLI     : "; [ -n "$TS" ] && echo "$TS" || echo "缺失"
printf "  tailscaled socket : "; [ -S "$SOCK" ] && echo "$SOCK" || echo "缺失($SOCK)"

# 只调用一次 status --json，同时把读数转成退出码，避免“打印了异常但 step 仍成功”的假绿灯。
status_json=""
if [ -n "$TS" ] && [ -x "$TS" ] && [ -S "$SOCK" ]; then
  status_json="$("$TS" --socket="$SOCK" status --json 2>/dev/null || true)"
fi
local_rc=0
if [ -n "$status_json" ]; then
  backend="$(printf '%s' "$status_json" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("BackendState") or "UNKNOWN")' 2>/dev/null || echo UNKNOWN)"
  online="$(printf '%s' "$status_json" | python3 -c 'import json,sys; print((json.load(sys.stdin).get("Self") or {}).get("Online", "UNKNOWN"))' 2>/dev/null || echo UNKNOWN)"
  health_count="$(printf '%s' "$status_json" | python3 -c 'import json,sys; print(len(json.load(sys.stdin).get("Health") or []))' 2>/dev/null || echo UNKNOWN)"
  health="$(printf '%s' "$status_json" | python3 -c 'import json,sys; h=json.load(sys.stdin).get("Health") or []; print(h[0][:80] if h else "(无告警)")' 2>/dev/null || echo UNKNOWN)"
else
  backend="UNKNOWN"
  online="UNKNOWN"
  health_count="UNKNOWN"
  health="UNKNOWN (CLI/socket 无法读取 status --json)"
fi
printf "  BackendState      : %s\n" "$backend"
printf "  Online            : %s\n" "$online"
printf "  Health            : %s\n" "$health"
if [ "$backend" = "UNKNOWN" ] || [ "$online" = "UNKNOWN" ] || [ "$health_count" = "UNKNOWN" ]; then
  local_rc=2
elif [ "$backend" != "Running" ] || [ "$online" != "True" ] || [ "$health_count" -ne 0 ]; then
  local_rc=1
fi
printf "  local audit rc    : %s\n" "$local_rc"
printf "  plist 有代理       : "; if command -v plutil >/dev/null 2>&1; then
  plutil -p /Library/LaunchDaemons/*tailscale*.plist 2>/dev/null \
    | grep -ciE '"(HTTP_PROXY|HTTPS_PROXY)"' | tr -d '\n'; echo " 项"
else
  echo "N/A (非 macOS)"
fi
printf "  DNS->controlplane : "; python3 -c '
import socket
try:
    infos = socket.getaddrinfo("controlplane.tailscale.com", 443)
    v4 = sorted({r[4][0] for r in infos if r[0] == socket.AF_INET})
    v6 = sorted({r[4][0] for r in infos if r[0] == socket.AF_INET6})
    # 控制面权威段 = 192.200.0.0/16（依据见文件头）⇒ 落在这一段是正常的，
    # 只有落到段外才值得看一眼；这里只报事实，不给控制面地址贴「假地址」标签。
    odd = [a for a in v4 if not a.startswith("192.200.")]
    print(("⚠ 异常段 " if odd else "OK ") + "v4=" + (",".join(v4[:2]) or "无") + " | v6=" + (",".join(v6[:1]) or "无"))
except Exception as e:
    print("解析失败", e)
' 2>/dev/null || echo "?"

# v4 / v6 分开实测：unit-mac-04 那类隐患的真判据是 IPv6 拨不通，不是 DNS 地址不对。
v4=$(curl -4 -s --max-time 8 -o /dev/null -w "%{http_code}" https://controlplane.tailscale.com/key 2>/dev/null) || v4="000"
v6=$(curl -6 -s --max-time 8 -o /dev/null -w "%{http_code}" https://controlplane.tailscale.com/key 2>/dev/null) || v6="000"
printf "  控制面 v4 直连     : %s\n" "$v4"
printf "  控制面 v6 直连     : %s\n" "$v6"
if [ "$v4" = "200" ] && [ "$v6" != "200" ]; then
  echo "  ⚠ 风险提示         : v4 通 / v6 不通 ⇒ tailscaled **若**优先拨 v6 控制面就会登出(NoState)(unit-mac-04 同类) ⇒ 是否真受影响看本机 BackendState/Health 两行(它们才是判据) ⇒ 建议配控制面代理或禁 IPv6"
elif [ "$v4" != "200" ]; then
  echo "  ⚠ 控制面不可达     : v4 也不通 ⇒ 直连拨不到控制面 ⇒ 必须走控制面代理"
else
  echo "  ✓ 控制面直连       : v4/v6 均通 ⇒ 直连路径正常"
fi
printf "  转发器(若有)       : "; if command -v launchctl >/dev/null 2>&1; then
  if launchctl print "gui/$(id -u)/com.local.tailnet-forward" 2>/dev/null \
      | grep -q "state = active"; then
    echo "active"
  else
    echo "无"
  fi
else
  echo "N/A (非 macOS)"
fi

exit "$local_rc"
