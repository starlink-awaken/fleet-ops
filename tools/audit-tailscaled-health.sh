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
# ⚠ 2026-12-22 名单口径订正(台账 §0.89): 旧名单是手写的 7 个 unit-* 别名,
#   与 inventory 的 tier=T0/T1 口径对不上 —— control-01/exec-host-01/infra-ops-01
#   是 T0 却没覆盖, 而 unit-nas-01 等 T1 又在里面; 更糟的是名单里的 unit-hv-02 /
#   unit-hv-03 / unit-net-01 在 inventory 里根本不是 id(它们只是 SSH 别名)。
#   ⇒ 名单改为「T0 全部 + 有 SSH 入口的 T1」, 用 SSH 别名做入口, 从 inventory 派生。
#   ⇒ 顺序固定, 便于日志比对; 新增 T0 机器漏登记会在这里立刻表现为"少一台"。
# ⚠ 2026-12-22 订正(§0.91): 上一版只认 ssh_alias, 把 genesis-obs-01 / infra-net-01
#   两台 T0 漏掉了 —— 它们的入口是 access_name(unit-ops-02 / unit-net-01), 与 ssh_alias
#   是同一套命名习惯, 但清单里没写 ssh_alias 字段。漏掉 = 两台 T0 从未被审计。
#   ⇒ 候选按 ssh_alias → access_name → id → aliases 依次试 ssh -G, 第一个能解析的胜出。
T0_NODES="${FLEETOPS_TAILSCALE_T0_NODES:-$(
  # ⚠ 中枢上 `python3` 是系统 3.9(无 tomllib), 必须挑 3.11+ 的解释器。
  PY=""
  for c in /opt/homebrew/bin/python3.13 /opt/homebrew/bin/python3.12 /opt/homebrew/bin/python3.11 /usr/bin/python3.13 /usr/local/bin/python3.13 python3; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import tomllib' >/dev/null 2>&1; then PY="$c"; break; fi
  done
  if [ -z "$PY" ]; then
    printf 'unit-mac-03'
  else
    # 从脚本所在目录的上一级定位仓库根（audit 在 tools/ 下）。
    FLEETOPS_ROOT="$(cd "$(dirname "$SCRIPT_PATH")/.." && pwd)" "$PY" - <<'PYEOF' 2>/dev/null || printf 'unit-mac-03'
import tomllib, subprocess, pathlib, os
root = pathlib.Path(os.environ["FLEETOPS_ROOT"])
try:
    data = tomllib.loads((root / "inventory" / "hosts.toml").read_text())
except Exception:
    raise SystemExit(1)
rows = []
for h in data.get("host", []):
    if h.get("status") != "active" or h.get("tier") not in ("T0", "T1"):
        continue
    # ⚠ T0 必须全部覆盖: 即便没有任何 SSH 入口也不丢, 用 tailnet IP 兜底
    #   (审计脚本对 tailnet IP 一样能 ssh; 无 SSH 入口的会在远端探测阶段记 UNKNOWN)。
    candidates = [h.get("ssh_alias"), h.get("access_name"), h["id"], *h.get("aliases", [])]
    entry = None
    for name in dict.fromkeys(c for c in candidates if c):
        r = subprocess.run(["ssh", "-G", name], capture_output=True, text=True)
        if r.returncode == 0:
            entry = name
            break
    if entry is None:
        if h.get("tier") != "T0":
            continue  # T1 没有入口就算了; T0 不能漏。
        entry = h.get("tailnet_ip") or h["id"]
    rows.append((0 if h.get("tier") == "T0" else 1, h["id"], entry))
for _, _id, entry in sorted(rows):
    print(entry, end=" ")
PYEOF
  fi
)}"

# 传输类失败的特征串(2026-12-22 定义)。
# ⚠ 背景: net-01 实测连续 6 次 SSH 全通、ping 0% 丢包、load 0.00, 但 100 次审计里
#   83 次被记成 FAILED —— 全部来自同一条 `Operation timed out`。
#   ⇒ 把「审计路径断了」和「服务健康异常」混判, 是告警疲劳的最大来源。
#   ⇒ 凡命中这些串, 一律归 UNKNOWN(2), 与「明确健康异常」(rc=1)分开。
TRANSPORT_ERROR_RE='operation timed out|connection timed out|timed out|no route to host|connection refused|permission denied|authentication|banner exchange|unknown port|host key verification failed|broken pipe|connection reset|could not resolve hostname'

# 纯 bash 超时封顶（macOS 无 GNU timeout；2026-12-30 加）：
# 原因：ConnectTimeout 只管 TCP 建连，ServerAlive 是 sshd 协议层心跳（远端子脚本卡死时 sshd 照常应答），
#   tailscale status --json 在本地 socket 假死时也会无限挂——无总超时会拖死整轮 --fleet 的 wait。
# 设计：( exec "$@" ) 使后台 PID 即命令本体；超时 SIGTERM(+2s 后 KILL)并输出含 "Operation timed out" 的
#   stderr（归传输类 UNKNOWN=2，不冒充 FAILED 节点故障）；看门狗子进程输出重定向 /dev/null 不占管道。
run_capped() {
  local _cap_s="$1"; shift
  # 用外层子 shell 的 3<&0 重定向把真实 stdin 交给 fd3（不用 exec 3<&0 内建：实测在部分 Linux bash 的
  # 命令替换里 exec 改 fd 会导致子 shell 异常退出 139）；内层后台任务显式 <&3 避免 bash 把 & 的 fd0 改成 /dev/null。
  # 超时判据用标记文件而非子进程退出码：OpenSSH 客户端收到 SIGTERM 会捕获并以 255 退出（非 143），
  # 仅靠退出码会把「SSH 超时被截断」漏判成远端失败(255 → FAILED)。标记文件与退出码解耦后统一判 124 超时。
  local _flag
  _flag="$(mktemp "${TMPDIR:-/tmp}/ts-audit-cap.XXXXXX")" || return 1
  (
    ( exec "$@" <&3 3>&- ) &
    _pid=$!
    (
      sleep "$_cap_s"
      if kill -0 "$_pid" 2>/dev/null; then
        printf '1\n' > "$_flag" 2>/dev/null || true
        kill -TERM "$_pid" 2>/dev/null
        sleep 2
        kill -KILL "$_pid" 2>/dev/null || true
      fi
    ) >/dev/null 2>&1 &
    _watch=$!
    wait "$_pid" 2>/dev/null
    _rc=$?
    kill -TERM "$_watch" 2>/dev/null
    wait "$_watch" 2>/dev/null
    if [ -s "$_flag" ]; then
      printf 'Operation timed out (capped after %ss)\n' "$_cap_s" >&2
      /bin/rm -f "$_flag"
      exit 124
    fi
    /bin/rm -f "$_flag"
    exit "$_rc"
  ) 3<&0
}

run_remote_audit() {
  local node="$1" primary_rc=0
  local _node_timeout="${FLEETOPS_TAILSCALE_NODE_TIMEOUT:-45}"
  local primary_output=""
  primary_output="$(run_capped "$_node_timeout" ssh -o BatchMode=yes -o ConnectTimeout=12 -o ServerAliveInterval=5 \
      -o ServerAliveCountMax=2 "$node" 'bash -s -- --local' < "$SCRIPT_PATH" 2>&1)"
  primary_rc=$?
  printf '%s\n' "$primary_output" | sed "s/^/[$node] /"
  if [ "$primary_rc" -eq 0 ]; then
    if grep -q 'local audit rc' <<<"$primary_output"; then
      return 0
    fi
    echo "[$node] audit result: UNKNOWN (远端 rc=0 但缺少 local audit rc 输出，疑似探针脚本未送达，拒绝假绿)"
    return 2
  fi

  # 对存在可靠 LAN 旁路的节点做第二路径复核，避免把“审计路径断”报成“主机故障”。
  # hub(unit-mac-03) 与单位 LAN 节点同网段(192.168.77.x)，直连即可，无需跳板。
  # unit-mac-04 的 Tailscale SSH 偶发在 banner 阶段超时，但 LAN 直连认证通过。
  local fallback_target="" fallback_label=""
  local fallback_output="" fallback_rc=0
  case "$node" in
    unit-nas-01)
      # NAS 的 Tailscale 在 Docker 容器内，SSH 账号无 Docker socket 权限。
      # ⚠ 2026-12-22 修正: 审计是在 hub(unit-mac-03) 上跑的, hub 与 NAS 同网段可直连。
      #   但若从**非 hub** 的机器手工跑 --fleet(本机 192.168.31.x 家庭网段), 直连 192.168.77.235
      #   必然超时 ⇒ 加 `-J unit-hv-01` 兜底, 保证两条路径都试。
      echo "[$node] primary tailnet SSH or CLI unavailable; check tailscale0 interface via direct LAN"
      nas_output="$(run_capped "$_node_timeout" ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=5 \
        -o ServerAliveCountMax=2 xiamingxing@192.168.77.235 \
        'ip addr show tailscale0 2>/dev/null; echo NAS_IFACE_RC=$?' 2>&1)"
      nas_rc=$?
      if [ "$nas_rc" -ne 0 ]; then
        echo "[$node] direct LAN unreachable; retry via unit-hv-01 jump"
        nas_output="$(run_capped "$_node_timeout" ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=5 \
          -o ServerAliveCountMax=2 -J unit-hv-01 xiamingxing@192.168.77.235 \
          'ip addr show tailscale0 2>/dev/null; echo NAS_IFACE_RC=$?' 2>&1)"
        nas_rc=$?
      fi
      printf '%s\n' "$nas_output" | sed "s/^/[$node] /"
      # ⚠ SC2337: pipefail 下 `echo | grep -q` 的退出码有竞态（grep 提前退出，
      #   echo 吃 SIGPIPE ⇒ 管道返回 141）。改用 here-string，避免整段判据偶发翻转。
      if grep -q 'UP,LOWER_UP' <<<"$nas_output" \
          && grep -q '100\.78\.228\.91' <<<"$nas_output"; then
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
    unit-ops-02)
      # genesis-obs-01 是 hv-01(285h-01, 192.168.77.33) 上的 LXC 100：
      # 按设计不向审计中枢用户开放公钥 SSH（直连 Permission denied 属预期边界），
      # 唯一合规只读入口是 PVE 宿主机 `pct exec 100`（2026-12-30 实测 rc=0）。
      echo "[$node] primary SSH not granted for audit user; audit LXC 100 via PVE host root@192.168.77.33 pct exec"
      obs_output="$(run_capped "$_node_timeout" ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=5 \
        -o ServerAliveCountMax=2 root@192.168.77.33 \
        'pct exec 100 -- bash -s -- --local' < "$SCRIPT_PATH" 2>&1)"
      obs_rc=$?
      printf '%s\n' "$obs_output" | sed "s/^/[$node] /"
      if [ "$obs_rc" -eq 0 ] && grep -q 'local audit rc' <<<"$obs_output"; then
        echo "[$node] audit result: OK (LXC 100 tailscaled verified via PVE hv-01 pct exec)"
        return 0
      fi
      if [ "$obs_rc" -eq 0 ]; then
        echo "[$node] audit result: UNKNOWN (pct exec rc=0 但缺少 local audit rc 输出，拒绝假绿)"
        return 2
      fi
      if [ "$obs_rc" -eq 2 ] || grep -Eqi "$TRANSPORT_ERROR_RE" <<<"$obs_output"; then
        echo "[$node] audit result: UNKNOWN (hv-01 pct exec 通道传输失败或容器内读数 UNKNOWN，未判定服务健康)"
        return 2
      fi
      echo "[$node] audit result: FAILED (LXC 100 tailscaled 明确健康异常, rc=${obs_rc})"
      return 1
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
      } | run_capped "$_node_timeout" ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=5 \
        -o ServerAliveCountMax=2 "$fallback_target" \
        'sh -s --' 2>&1 | sed "s/^/[$node] /")"
      fallback_rc=$?
    else
      fallback_output="$(run_capped "$_node_timeout" ssh -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=5 \
        -o ServerAliveCountMax=2 "$fallback_target" \
        'bash -s -- --local' < "$SCRIPT_PATH" 2>&1 | sed "s/^/[$node] /")"
      fallback_rc=$?
    fi
    printf '%s\n' "$fallback_output"
    # 两条路径都走不通且是传输类错误 ⇒ 观测受限, 不是"服务坏了"。
    # ⚠ SC2337: 用 here-string 取代 `printf | grep -q`，避免 pipefail 竞态误判。
    if [ "$fallback_rc" -ne 0 ] \
        && grep -Eqi "$TRANSPORT_ERROR_RE" <<<"$fallback_output"; then
      echo "[$node] audit result: UNKNOWN (Tailscale SSH 与 LAN fallback 均不可达，未判定服务健康)"
      return 2
    fi
    if [ "$fallback_rc" -eq 0 ] && ! grep -q 'local audit rc' <<<"$fallback_output"; then
      echo "[$node] audit result: UNKNOWN (fallback rc=0 但缺少 local audit rc 输出，拒绝假绿)"
      return 2
    fi
    return "$fallback_rc"
  fi
  # 主路径失败且没有 LAN 旁路: 同样是传输类错误 ⇒ UNKNOWN, 不冒充 FAILED。
  if [ "$primary_rc" -ne 0 ] && grep -Eqi "$TRANSPORT_ERROR_RE" <<<"$primary_output"; then
    echo "[$node] audit result: UNKNOWN (审计 SSH 链路传输失败，未判定服务健康)"
    return 2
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

  # 并行预跑 §0.90 延时复测（2026-12-31 性能修复）：
  # 首轮各节点审计本就并行，但旧版把 30s 延时 + 复测放在下面的串行汇总循环里逐节点执行，
  # N 个节点命中瞬态签名就串行多花 N×(30s+复测)，实测把 cycle 拖到 ~7.5min、每 5min cron 隔轮 skip。
  # 这里先等首轮全部完成，再对所有命中瞬态签名的节点【并行】延时复测一次（并发语义与单节点重试完全相同），
  # 汇总循环只读取预跑结果，判据、文案与计数口径一字不改。
  for job in $fleet_jobs; do
    wait "${job#*:}" || true
  done
  recheck_pids=""
  for job in $fleet_jobs; do
    _ri="${job%%:*}"
    _rrc="$(cat "$fleet_tmp/$_ri.rc" 2>/dev/null || echo 1)"
    if [ "$_rrc" -ne 0 ] && [ "$_rrc" -ne 2 ] \
       && grep -q 'BackendState      : Running' "$fleet_tmp/$_ri.out" 2>/dev/null \
       && grep -q 'Online            : False' "$fleet_tmp/$_ri.out" 2>/dev/null; then
      (
        sleep "${FLEETOPS_TAILSCALE_RECHECK_SLEEP:-30}"
        _rn="$(cat "$fleet_tmp/$_ri.node" 2>/dev/null || true)"
        if [ "$_rn" = "$self_host" ]; then
          bash "$SCRIPT_PATH" --local >"$fleet_tmp/$_ri.recheck.out" 2>&1
          printf '%s\n' "$?" > "$fleet_tmp/$_ri.rc2"
        else
          run_remote_audit "$_rn" >"$fleet_tmp/$_ri.recheck.out" 2>&1
          printf '%s\n' "$?" > "$fleet_tmp/$_ri.rc2"
        fi
      ) &
      recheck_pids="$recheck_pids $!"
    fi
  done
  for _rp in $recheck_pids; do
    wait "$_rp" || true
  done

  rc=0
  unknown=0
  total=0
  for job in $fleet_jobs; do
    node_index="${job%%:*}"
    pid="${job#*:}"
    wait "$pid" || true
    cat "$fleet_tmp/$node_index.out"
    node="$(cat "$fleet_tmp/$node_index.node" 2>/dev/null || true)"
    node_rc="$(cat "$fleet_tmp/$node_index.rc" 2>/dev/null || echo 1)"
    total=$((total + 1))
    # 内层 run_remote_audit 已经为"观测受限"写过 audit result 行 ⇒ 不重复贴。
    already=$(grep -c 'audit result:' "$fleet_tmp/$node_index.out" 2>/dev/null || true)
    if [ "$node_rc" -eq 2 ]; then
      [ "${already:-0}" -eq 0 ] && echo "[$node] audit result: UNKNOWN (未判定服务健康)"
      # ⚠ UNKNOWN 不计入失败退出码: 观测受限 ≠ 节点故障。
      #   2026-12-22 前把 SSH 超时当 FAILED ⇒ 100 次里 83 次 rc=1, 告警被噪声淹没。
      # ⚠ 但「全是 UNKNOWN」等于审计器本身瞎了(2026-12-22 §0.91): 此时 exit 0 会
      #   让一次全网故障看起来"全绿"。过半节点观测不到 ⇒ 记为观测面失效, exit 1。
      unknown=$((unknown + 1))
      continue
    fi
    if [ "$node_rc" -ne 0 ]; then
      # §0.90 遗留 / §0.91: 掉线自愈窗口实测 2–8 分钟 ⇒ 首次 `Online=False` 很可能是
      #   TCP 重传风暴的**瞬态**, 不代表节点真故障。只对这一确凿瞬态签名
      #   (`BackendState=Running` + `Online=False`) 补一次延时复测:
      #   复测自愈 ⇒ 记 TRANSIENT 不判死; 仍失败 ⇒ 真故障 FAILED。
      #   真宕机(BackendState != Running)与传输类(rc=2 已在上分支)都不进这里, 不复核。
      if grep -q 'BackendState      : Running' "$fleet_tmp/$node_index.out" 2>/dev/null \
         && grep -q 'Online            : False' "$fleet_tmp/$node_index.out" 2>/dev/null; then
        echo "[$node] 首次判掉线且命中 §0.90 瞬态签名, ${FLEETOPS_TAILSCALE_RECHECK_SLEEP:-30}s 后复测一次…（并行预跑结果）"
        if [ -s "$fleet_tmp/$node_index.recheck.out" ]; then
          cat "$fleet_tmp/$node_index.recheck.out"
        fi
        _pre_rc="$(cat "$fleet_tmp/$node_index.rc2" 2>/dev/null || echo 1)"
        case "$_pre_rc" in ''|*[!0-9]*) _pre_rc=1 ;; esac
        ( exit "$_pre_rc" )
        rc2=$?
        if [ "$rc2" -eq 0 ]; then
          echo "[$node] audit result: TRANSIENT (复测已自愈, §0.90 重传风暴瞬态, 不计失败)"
          continue
        elif [ "$rc2" -eq 2 ]; then
          unknown=$((unknown + 1))
          echo "[$node] audit result: UNKNOWN (复测传输失败, 未判定服务健康)"
          continue
        fi
      fi
      echo "[$node] audit result: FAILED (明确健康异常或 SSH 不可达)"
      rc=1
    fi
  done
  if [ "$total" -gt 0 ] && [ "$unknown" -gt $((total / 2)) ]; then
    echo "tailscale_t0_audit: 观测面失效 —— $unknown/$total 节点 UNKNOWN(过半), 不是健康"
    rc=1
  fi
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
  status_json="$(run_capped 10 "$TS" --socket="$SOCK" status --json 2>/dev/null || true)"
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
# ⚠ 2026-12-22 §0.91: 区分「节点掉线」与「节点有降级告警」。
#   实测: 285h-03/studio-ts/unit-studio 三台的 Health 是「could not connect to the
#   'Alibaba-Beijing' relay server」, 但 Online=True —— 节点在 tailnet 里是活的,
#   只是某个 DERP 区域不通(单条中继故障)。此前 health_count != 0 一律判 FAILED,
#   把「降级」和「宕机」混为一谈 ⇒ 告警噪声。
#   判据收敛为:
#     - BackendState != Running 或 Online != True  ⇒ 真掉线 (rc=1)
#     - Online=True 但 Health 非空                ⇒ 降级 (rc=0, 打 WARN 不判死)
#     - 读不到                                    ⇒ UNKNOWN (rc=2)
if [ "$backend" = "UNKNOWN" ] || [ "$online" = "UNKNOWN" ] || [ "$health_count" = "UNKNOWN" ]; then
  local_rc=2
elif [ "$backend" != "Running" ] || [ "$online" != "True" ]; then
  local_rc=1
elif [ "$health_count" -ne 0 ]; then
  printf "  ⚠ 降级告警        : 节点 Online=True, 但 Health 非空(单条中继/路径故障, 非宕机)\n"
fi
printf "  local audit rc    : %s\n" "$local_rc"
printf "  plist 有代理       : "; if command -v plutil >/dev/null 2>&1; then
  plutil -p /Library/LaunchDaemons/*tailscale*.plist 2>/dev/null \
    | grep -ciE '"(HTTP_PROXY|HTTPS_PROXY)"' | tr -d '\n'; echo " 项"
else
  echo "N/A (非 macOS)"
fi
# getaddrinfo 在 C 层阻塞时 Python 自身无超时约束（2026-12-31 studio-ts 实测卡 15~40s），必须外套 run_capped 5s 硬上限。
printf "  DNS->controlplane : "; run_capped 5 python3 -c '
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
  # SC2337: 用命令替换接 here-string，避免 pipefail 下 grep -q 的竞态。
  _forwarder_out="$(launchctl print "gui/$(id -u)/com.local.tailnet-forward" 2>/dev/null || true)"
  if grep -q "state = active" <<<"$_forwarder_out"; then
    echo "active"
  else
    echo "无"
  fi
else
  echo "N/A (非 macOS)"
fi

exit "$local_rc"
