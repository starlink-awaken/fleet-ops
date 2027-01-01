#!/bin/bash
# fleet-task-audit.sh — 任务与开机任务统一巡检（阶段 5，v2）
# 只读采集；异常仅报告不处置。
# 注意：bash 3.2 下 <(cmd <<'HEREDOC') 会触发 fd 冲突/重复 fork，故 Python 代码先写临时文件再执行。
set -u
FLEET_REPO="${FLEET_OPS_REPO:-$HOME/Project/fleet-ops}"
OUT="$HOME/.local/state/fleet-ops/task-audit.jsonl"
ts() { date -u +%Y-%m-%dT%H:%M:%SZ; }
mkdir -p "$(dirname "$OUT")"

TMP_DIR=$(mktemp -d "${TMPDIR:-/tmp}/fleet-task-audit.XXXXXX") || exit 2
LOCK_DIR="$HOME/.local/state/fleet-ops/task-audit.lock.d"
if ! mkdir "$LOCK_DIR" 2>/dev/null; then
  _now=$(date +%s)
  _mtime=$(stat -f %m "$LOCK_DIR" 2>/dev/null || stat -c %Y "$LOCK_DIR" 2>/dev/null || echo 0)
  if [ "${_mtime:-0}" -gt 0 ] 2>/dev/null && [ "$((_now - _mtime))" -gt 900 ]; then
    rm -rf "$LOCK_DIR" 2>/dev/null || true
  fi
  if ! mkdir "$LOCK_DIR" 2>/dev/null; then
    rm -rf "$TMP_DIR"
    echo "fleet-task-audit: 上一轮仍在运行，跳过本轮"
    exit 0
  fi
fi
trap 'rm -rf "$TMP_DIR" "$LOCK_DIR" 2>/dev/null || true' EXIT
: > "$OUT"
TMP_PY="$TMP_DIR/meta.py"
TMP_LIST="$TMP_DIR/nodes.txt"

REMOTE_SNIP='
import json,os,subprocess,shutil
env=dict(os.environ, LC_ALL="C")
def safe_run(cmd):
    if not shutil.which(cmd[0]):
        return ""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=15)
        return r.stdout or ""
    except Exception:
        return ""
failed=[t for l in safe_run(["systemctl","list-units","--type=service","--state=failed","--no-legend","--no-pager","--plain"]).splitlines() for t in l.split() if t.endswith(".service")]
enabled=safe_run(["systemctl","list-unit-files","--type=service","--state=enabled","--no-legend","--no-pager","--plain"])
SYS={"apt","apache","apparmor","blk","chrony","console","cron","dbus","getty","ssh","systemd","rsyslog","networkd","resolved","logrotate","man-db","unattended","ufw","e2scrub","fstrim","dpkg","motd","qemu","pve","proxmox","spice","lxc","tailscaled","docker","containerd","grub","keyboard","nvmefc","nvmf","smartd","apport","finalrd","plymouth","polkit","rsync","remote-fs","setvtrgb"}
custom=[l.split()[0] for l in enabled.splitlines() if l.split() and l.split()[0].endswith(".service") and l.split()[0].split(".")[0].rstrip("0123456789-") not in SYS and not l.split()[0].startswith("cloud-")]
cron=safe_run(["crontab","-l"])
cronn=len([l for l in cron.splitlines() if l.strip() and not l.startswith("#")])
print(json.dumps({"failed":failed,"enabled_custom":len(custom),"cron":cronn}))
'

cat > "$TMP_PY" <<'PYMETA'
import re, sys
wanted = ["bot-01","bot-02","bot-03","bot-04","bot-05","bot-06","bot-07","bot-08","infra-ops-01","exec-host-01","285h-01","285h-02","285h-03","infra-net-01"]
text = open(sys.argv[1], encoding="utf-8").read()
parts = re.split(r'(?m)^\[\[([A-Za-z0-9_]+)\]\]\s*$', text)
alias_map = {
    "unit-bot-01":"bot-01","unit-bot-02":"bot-02","unit-bot-03":"bot-03","unit-bot-04":"bot-04",
    "unit-bot-05":"bot-05","unit-bot-06":"bot-06","unit-bot-07":"bot-07","unit-bot-08":"bot-08",
    "unit-ops-01":"infra-ops-01","unit-hv-02":"exec-host-01","unit-net-01":"infra-net-01",
}
seen = {}
found = {}
for i in range(1, len(parts) - 1, 2):
    if parts[i] != "host":
        continue
    body = parts[i + 1]
    def val(k):
        m = re.search(r'(?m)^[ \t]*' + re.escape(k) + r'[ \t]*=[ \t]*"([^"]*)"', body)
        return m.group(1) if m else ""
    hid = val("id")
    label = hid if hid in wanted else (alias_map.get(val("access_name")) or alias_map.get(hid))
    if label and label in wanted and label not in seen:
        seen[label] = True
        found[label] = f"{label}|{val('lan_ip') or val('tailnet_ip')}|{val('tailnet_ip')}|{val('ssh_user') or 'root'}"
for w in wanted:
    if w in found:
        print(found[w])
PYMETA

n_total=0
n_up_linux=0
if python3 -B "$TMP_PY" "$FLEET_REPO/inventory/hosts.toml" > "$TMP_LIST" 2>/dev/null && [ -s "$TMP_LIST" ]; then
  while IFS='|' read -r name ip ts_ip user; do
    [ -n "$name" ] || continue
    n_total=$((n_total + 1))
    used_ip="$ip"
    data=$(printf '%s\n' "$REMOTE_SNIP" | ssh -o BatchMode=yes -o ConnectionAttempts=1 -o ConnectTimeout=4 -o StrictHostKeyChecking=no "$user@$ip" python3 - 2>/dev/null || true)
    case "$data" in
      *'"failed"'*) : ;;
      *)
        if [ -n "$ts_ip" ] && [ "$ts_ip" != "$ip" ]; then
          used_ip="$ts_ip"
          data=$(printf '%s\n' "$REMOTE_SNIP" | ssh -o BatchMode=yes -o ConnectionAttempts=1 -o ConnectTimeout=5 -o StrictHostKeyChecking=no "$user@$ts_ip" python3 - 2>/dev/null || true)
        fi
        ;;
    esac
    if [ -n "$data" ] && [[ "$data" == *'"failed"'* ]]; then
      failed=$(python3 -c 'import json,sys; d=json.loads(sys.stdin.read()); print(",".join(d["failed"]) or "(none)")' <<< "$data" 2>/dev/null || echo unreachable)
      enabled=$(python3 -c 'import json,sys; print(json.loads(sys.stdin.read())["enabled_custom"])' <<< "$data" 2>/dev/null || echo 0)
      cronn=$(python3 -c 'import json,sys; print(json.loads(sys.stdin.read())["cron"])' <<< "$data" 2>/dev/null || echo 0)
    else
      failed="unreachable"; enabled=0; cronn=0
    fi
    local_ssh_ok=true; [ "$failed" = "unreachable" ] && local_ssh_ok=false
    [ "$local_ssh_ok" = "true" ] && n_up_linux=$((n_up_linux + 1))
    echo "{\"ts\":\"$(ts)\",\"node\":\"$name\",\"type\":\"linux\",\"ssh_via_ip\":\"$used_ip\",\"ssh_ok\":$local_ssh_ok,\"failed_services\":\"$failed\",\"enabled_custom_services\":${enabled:-0},\"cron_entries\":${cronn:-0}}" >> "$OUT"
  done < "$TMP_LIST"
fi

# ---- MBP ----
# launchctl list 列序为 PID Status Label：仅当 PID="-"（当前未在运行）且上次退出码非 0 才判失败。
# 正在运行的守护进程（PID 为数字、state=running）的 $2 只是上一轮退出码（如 KeepAlive 重拉后的 -15 SIGTERM / 255），不代表当前故障。
agents_failed=$(launchctl list 2>/dev/null | awk '$1 == "-" && $2 != 0 && $2 != "-" {print $3}' | grep -v "^com\.apple\." | paste -sd, - || true)
agents_total=$(ls ~/Library/LaunchAgents/*.plist 2>/dev/null | wc -l | tr -d ' ' || echo 0)
daemons_total=$(ls /Library/LaunchDaemons/*.plist 2>/dev/null | grep -v com.apple | wc -l | tr -d ' ' || echo 0)
mbp_cron=$(crontab -l 2>/dev/null | grep -vc "^#" || true)
[ -z "$agents_failed" ] && agents_failed="(none)"
[ -z "$mbp_cron" ] && mbp_cron=0
echo "{\"ts\":\"$(ts)\",\"node\":\"mbp\",\"type\":\"macos\",\"failed_launchagents\":\"$agents_failed\",\"launchagents_total\":${agents_total:-0},\"launchdaemons_total\":${daemons_total:-0},\"cron_entries\":${mbp_cron:-0}}" >> "$OUT"

# ---- 摘要（文本输出到 stdout，不写入 .jsonl 以保持纯 JSONL）----
fail_linux=$(grep '"type":"linux"' "$OUT" | grep '"ssh_ok":true' | grep -cv '"failed_services":"(none)"' || true)
fail_mac=$(grep '"node":"mbp"' "$OUT" | grep -cv '"failed_launchagents":"(none)"' || true)
echo "=== 巡检完成 ==="
echo "Linux 可采集节点: ${n_up_linux} / ${n_total}，异常节点: ${fail_linux}"
echo "MBP 异常 LaunchAgent: $fail_mac 个（已滤 com.apple.*）"
echo "--- 非苹果异常明细 ---"
grep '"node":"mbp"' "$OUT" | grep -o '"failed_launchagents":"[^"]*"' | tr ',' '\n' | grep -v 'com.apple\|"failed\|"$' || true
grep '"type":"linux"' "$OUT" | grep '"ssh_ok":true' | grep -v '"failed_services":"(none)"' || echo "(Linux 可连通节点服务全部正常)"
echo "--- SSH 不可达节点（网络/连接层，非服务失败）---"
grep '"type":"linux"' "$OUT" | grep '"ssh_ok":false' || echo "(无)"

if [ -x "$HOME/Project/fleet-ops/tools/check-registry-drift.sh" ]; then
  if "$HOME/Project/fleet-ops/tools/check-registry-drift.sh" >/dev/null 2>&1; then
    echo "注册表一致性: ✅ 一致"
  else
    echo "注册表一致性: ⚠️ 存在不一致（详见 check-registry-drift.sh 输出）"
  fi
fi

if [ -x "$HOME/Project/fleet-ops/tools/fleet-targets-drift.sh" ]; then
  DRIFT_OUT=$("$HOME/Project/fleet-ops/tools/fleet-targets-drift.sh" 2>/dev/null || true)
  REMOVED_CNT=$(echo "$DRIFT_OUT" | sed -n 's/.*file_sd 中有但 tailnet 中不存在（\([0-9]*\)）.*/\1/p')
  if [ -z "$REMOVED_CNT" ] || [ "$REMOVED_CNT" = "0" ]; then
    echo "采集目标漂移: ✅ file_sd 所有目标都在 tailnet 中"
  else
    echo "采集目标漂移: ⚠️ $REMOVED_CNT 个 file_sd 目标不在 tailnet（详见 fleet-targets-drift.sh）"
  fi
fi


if [ -f "$FLEET_REPO/tools/prometheus_rules_drift.py" ] && [ -d "$FLEET_REPO/deploy/prometheus-rules" ]; then
  if python3 "$FLEET_REPO/tools/prometheus_rules_drift.py" >/dev/null 2>&1; then
    echo "告警规则快照漂移: ✅ 仓内快照与线上 *.rules.yml 一致"
  else
    echo "告警规则快照漂移: ⚠️ 存在规则文件漂移（详见 tools/prometheus_rules_drift.py 输出）"
  fi
fi

exit 0
