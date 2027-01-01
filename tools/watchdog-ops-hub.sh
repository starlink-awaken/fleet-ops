#!/bin/sh
# 运维中枢进程看门狗（cron 驱动，不依赖 GUI 登录会话）
#
# 背景：macOS LaunchAgent 只在该用户有 GUI 会话时运行。unit-mac-03 作为无人值守
# 中枢，停在登录窗口时全部 LaunchAgent 静默停止（实测曾导致采集中断 90 分钟）。
# cron 由系统 cron 守护执行，不受此限制 ⇒ 用 cron 每分钟兜底拉起中枢进程。
#
# 幂等：进程已在跑则什么都不做；不在跑则拉起并记一行日志。
# 与 launchd 共存：若将来装了 LaunchDaemon，本脚本检测到进程在跑会自动让路。

set -u

# cron 默认 PATH=/usr/bin:/bin 不含 /usr/sbin（macOS lsof 在 /usr/sbin/lsof）——
# 2026-12-31 实测中枢 cron 每 2min 因 lsof rc127 全部走 TCP 兜底并刷 5 条"lsof 不可见" note。
PATH="${FLEET_OPS_EXTRA_PATH:+$FLEET_OPS_EXTRA_PATH:}/usr/sbin:/usr/bin:/sbin:/bin:/opt/homebrew/bin"
export PATH

REPO="${FLEET_REPO:-$HOME/Project/fleet-ops}"
STATE="${FLEET_OPS_STATE:-$HOME/.local/state/fleet-ops}"
LOG_DIR="$STATE/watchdog"
mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/watchdog.log"

stamp() { date -u +%FT%TZ; }

# 只在中枢节点运行（其余节点不承载中枢服务）。
ME_HOST="${FLEET_OPS_ME_HOST:-$(hostname -s 2>/dev/null || hostname)}"
case "$ME_HOST" in
  unit-mac-03) : ;;
  *) exit 0 ;;
esac

ensure() {
  _name="$1"; _port="$2"; _cwd="$3"; _cmd="$4"
  # ⚠ lsof 可能因权限看不到在跑的进程（2026-12-14 实测）：
  #   服务实际在跑（pid 存在），但 lsof 那一刻为空 ⇒ 误判"无监听"
  #   ⇒ 试图拉起 ⇒ **Address already in use** ⇒ 误报"自动恢复失败" crit。
  #   （实测 events.jsonl 里 5 个服务 count=47、age=0，全在跑却全报失败）
  # 修法：lsof 看不到时用 **TCP 探测兜底**（与 SERVICE-OPS §11.3 同思路）。
  if lsof -nP -iTCP:"$_port" -sTCP:LISTEN >/dev/null 2>&1; then
    return 0   # 已在跑
  fi
  if nc -z -w 1 127.0.0.1 "$_port" >/dev/null 2>&1; then
    echo "$(stamp) [note] $_name (port $_port) lsof 不可见但 TCP 可连 ⇒ 视为在跑" >> "$LOG"
    return 0
  fi
  echo "$(stamp) [restart] $_name (port $_port 无监听)" >> "$LOG"
  ( cd "$_cwd" && nohup sh -c "$_cmd" > "$LOG_DIR/$_name.out" 2>&1 & )
  sleep 3
  if lsof -nP -iTCP:"$_port" -sTCP:LISTEN >/dev/null 2>&1 \
     || nc -z -w 1 127.0.0.1 "$_port" >/dev/null 2>&1; then
    echo "$(stamp) [ok] $_name 已拉起" >> "$LOG"
    # 恢复成功则清除可能存在的历史告警
    # ⚠ codex 第二轮 2.5：recover 失败原先被 `|| true` 完全吞掉。
    #   若 recover 一直失败，服务虽被拉起但**历史告警永不清** ⇒ 告警面长期脏。
    #   改为失败写进 watchdog 日志（该日志是运维查证入口）。
    # ⚠ 2026-12-14 修复：`notify.py recover` **不接受 --host/--check**
    #   （它的用法只有 `recover` 一个子命令，内部走 events 的恢复机制）。
    #   原来传 --host/--check 会直接 argparse 报错 ⇒ 退出非零 ⇒
    #   被 `|| true` 咽掉 ⇒ **历史告警永远不清**（实测残留 5 条 ops-hub crit）。
    # 正确做法：用 `resolve --host --check`（与 selfcheck 的清告警同口径）。
    if ! /opt/homebrew/bin/python3.13 -B "$REPO/tools/notify.py" resolve \
         --host "$ME_HOST" --check "ops-hub:$_name" >/dev/null 2>&1; then
      echo "$(stamp) [WARN] $_name 已拉起，但告警 resolve 失败（历史告警可能仍挂）" >> "$LOG"
    fi
    return 0
  fi
  echo "$(stamp) [FAIL] $_name 拉起失败（见 $LOG_DIR/$_name.out）" >> "$LOG"
  # 自监控告警：看门狗本身恢复失败时, 必须让人知道——否则整个中枢静默失效。
  /opt/homebrew/bin/python3.13 -B "$REPO/tools/notify.py" send \
    --host "$ME_HOST" --check "ops-hub:$_name" --severity crit \
    --msg "运维中枢服务 $_name (:$_port) 自动恢复失败，需人工介入。详见 $LOG_DIR/$_name.out" \
    >/dev/null 2>&1 || echo "$(stamp) [warn] 告警发送失败" >> "$LOG"
  return 1
}

# 舰队主 Prometheus 在 MBP 回环 127.0.0.1:9091（Basic Auth），而 tailnet 19443 等端口受 ACL 限制未放行，
# 端口 22（SSH）已放行且免密可用：经 SSH 建 mac-03 回环 127.0.0.1:19091 → MBP 127.0.0.1:9091 转发并纳入 ensure 守护。
ensure prom-forward 19091 "$HOME" \
  "exec /usr/bin/ssh -N -T -i \"\$HOME/.ssh/id_ed25519\" -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=8 -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -o GatewayPorts=no -L 127.0.0.1:19091:127.0.0.1:9091 xiamingxing@100.68.80.44"

# 服务探测器 fleet_service_probe 仅绑 MBP 回环 127.0.0.1:9200（跨机直连不可达），
# 同样经已放行的 SSH 22 建 mac-03 回环 127.0.0.1:19200 → MBP 127.0.0.1:9200 转发；
# 中枢 HawkUI 由 hawkui.env 配 FLEET_PROBE_URL=http://127.0.0.1:19200 消费。
ensure service-probe-forward 19200 "$HOME" \
  "exec /usr/bin/ssh -N -T -i \"\$HOME/.ssh/id_ed25519\" -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=8 -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -o GatewayPorts=no -L 127.0.0.1:19200:127.0.0.1:9200 xiamingxing@100.68.80.44"

# 可选本地环境覆盖文件（如 FLEET_PROM_URL 指向远端可认证 Prometheus；不入库密钥，密钥仍走 0600 密码文件）
ensure hawkui 3000 "$REPO/hawkui" \
  "if [ -f \"\$HOME/.config/fleet-ops/hawkui.env\" ]; then . \"\$HOME/.config/fleet-ops/hawkui.env\"; fi; exec ./.venv/bin/python -B server.py"


ensure world-observatory 18633 "$REPO" \
  "export PYTHONPATH='$REPO'; exec /opt/homebrew/bin/python3.13 -B -m world_observatory.server --port 18633 --genesis-root '$HOME/Project/genesis-ops' --allow-host 'unit-mac-03.starling-lungfish.ts.net:18633' --allow-host 'unit-mac-03.starling-lungfish.ts.net' --allow-host 'world-observatory.starling-lungfish.ts.net' --allow-host 'world-observatory'"

# 体系实时观察台（只读聚合层，10 秒刷新）
ensure ops-console 18634 "$REPO" \
  "exec /opt/homebrew/bin/python3.13 -B tools/ops_console.py --port 18634"

# 2026-12-14 纳入：这两个此前不归看门狗管，挂了只能靠人发现。
# services-api = 服务清单/告警面 API（运维台的数据库）；fleet-hub = 任务对账。
# 它们都已是网关 upstream 的主后端 ⇒ 主挂时网关虽会切备用，但
# **主不自动恢复**会让"切换"变成永久降级，所以必须由看门狗拉起。
ensure services-api 18636 "$REPO" \
  "exec /opt/homebrew/bin/python3.13 -B tools/services_api.py --port 18636"
ensure fleet-hub 18637 "$REPO" \
  "exec /opt/homebrew/bin/python3.13 -B tools/fleet_hub.py --port 18637"

# 采集器：用 state.json 的 age 判断，超过 15 分钟视为停滞。
python3 - "$STATE/state.json" <<'PYEOF' >> "$LOG" 2>&1
import json, subprocess, sys, time
from pathlib import Path
p = Path(sys.argv[1])
try:
    d = json.loads(p.read_text())
    age = time.time() - d.get("ts", 0)
except Exception as exc:
    age = 10**9
if age > 900:
    print("%s [restart] collector (state age %.0fs)" % (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), age))
    subprocess.Popen(["/bin/sh", str(Path.home() / "Project/fleet-ops/tools/cycle.sh")],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
PYEOF

# 日志滚动：只保留最近 2000 行。
if [ -f "$LOG" ]; then
  _lines=$(wc -l < "$LOG" 2>/dev/null || echo 0)
  if [ "$_lines" -gt 2000 ]; then
    tail -n 1000 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
  fi
fi
