#!/bin/bash
# fleet-task-audit.sh — 任务与开机任务统一巡检（阶段 5，v2）
# v2 修复：远端采集改为下发临时脚本执行（避免多层引号转义丢失管道）；
#          MBP failed 过滤 com.apple.*（系统代理非零退出为常态）
# 边界：只读采集；异常仅报告不处置
set -u
OUT="$HOME/.local/state/fleet-ops/task-audit.jsonl"
ts() { date -u +%Y-%m-%dT%H:%M:%SZ; }
: > "$OUT"

REMOTE_SNIP='
import json,subprocess
failed=subprocess.run(["systemctl","list-units","--type=service","--state=failed","--no-legend"],capture_output=True,text=True).stdout
failed=[l.split()[0] for l in failed.splitlines() if l.strip()]
enabled=subprocess.run(["systemctl","list-unit-files","--type=service","--state=enabled","--no-legend"],capture_output=True,text=True).stdout
SYS={"apt","apache","apparmor","blk","chrony","console","cron","dbus","getty","ssh","systemd","rsyslog","networkd","resolved","logrotate","man-db","unattended","ufw","e2scrub","fstrim","dpkg","motd","qemu","pve","proxmox","spice","lxc","tailscaled","docker","containerd","grub","keyboard","nvmefc","nvmf","smartd","apport","finalrd","plymouth","polkit","rsync","remote-fs","setvtrgb"}
custom=[l.split()[0] for l in enabled.splitlines() if l.strip() and not l.split()[0].split(".")[0].rstrip("0123456789-") in SYS and not l.split()[0].startswith("cloud-")]
cron=subprocess.run(["crontab","-l"],capture_output=True,text=True).stdout
cronn=len([l for l in cron.splitlines() if l.strip() and not l.startswith("#")])
print(json.dumps({"failed":failed,"enabled_custom":len(custom),"cron":cronn}))
'

NODES=(
  "bot-01|100.99.63.14|root" "bot-02|100.82.35.75|root" "bot-03|100.105.254.65|root"
  "bot-04|100.107.14.44|root" "bot-05|100.71.54.25|root" "bot-06|100.75.196.93|root"
  "bot-07|100.68.58.50|root" "bot-08|100.84.1.123|root"
  "infra-ops-01|100.111.221.105|ops" "exec-host-01|100.100.39.106|root"
  "285h-01|100.101.117.120|root" "285h-02|100.110.196.119|root" "285h-03|100.115.136.50|root"
  "infra-net-01|100.127.82.84|ops"
)
for entry in "${NODES[@]}"; do
  IFS='|' read -r name ip user <<< "$entry"
  data=$(ssh -o BatchMode=yes -o ConnectTimeout=8 "$user@$ip" "python3 - <<'PYEOF'
$REMOTE_SNIP
PYEOF" 2>/dev/null)
  if [ -n "$data" ] && echo "$data" | grep -q '"failed"'; then
    failed=$(echo "$data" | python3 -c 'import json,sys;d=json.load(sys.stdin);print(",".join(d["failed"]) or "(none)")' 2>/dev/null)
    enabled=$(echo "$data" | python3 -c 'import json,sys;print(json.load(sys.stdin)["enabled_custom"])' 2>/dev/null)
    cronn=$(echo "$data" | python3 -c 'import json,sys;print(json.load(sys.stdin)["cron"])' 2>/dev/null)
  else
    failed="unreachable"; enabled=0; cronn=0
  fi
  echo "{\"ts\":\"$(ts)\",\"node\":\"$name\",\"type\":\"linux\",\"failed_services\":\"$failed\",\"enabled_custom_services\":${enabled:-0},\"cron_entries\":${cronn:-0}}" >> "$OUT"
done

# ---- MBP ----
agents_failed=$(launchctl list 2>/dev/null | awk '$2 != 0 && $2 != "-" && $1 != "PID" {print $3}' | grep -v "^com\.apple\." | paste -sd, -)
agents_total=$(ls ~/Library/LaunchAgents/*.plist 2>/dev/null | wc -l | tr -d ' ')
daemons_total=$(ls /Library/LaunchDaemons/*.plist 2>/dev/null | grep -v com.apple | wc -l | tr -d ' ')
mbp_cron=$(crontab -l 2>/dev/null | grep -vc "^#")
[ -z "$agents_failed" ] && agents_failed="(none)"
[ -z "$mbp_cron" ] && mbp_cron=0
echo "{\"ts\":\"$(ts)\",\"node\":\"mbp\",\"type\":\"macos\",\"failed_launchagents\":\"$agents_failed\",\"launchagents_total\":${agents_total:-0},\"launchdaemons_total\":${daemons_total:-0},\"cron_entries\":${mbp_cron:-0}}" >> "$OUT"

# ---- 摘要 ----
fail_linux=$(grep '"type":"linux"' "$OUT" | grep -cv '"failed_services":"(none)"' || true)
fail_mac=$(grep '"node":"mbp"' "$OUT" | grep -cv '"failed_launchagents":"(none)"' || true)
echo "=== 巡检完成 ==="
echo "Linux 异常节点: $fail_linux / ${#NODES[@]}"
echo "MBP 异常 LaunchAgent: $(echo "$agents_failed" | tr ',' '\n' | grep -vc '^$' || echo 0) 个（已滤 com.apple.*）"
echo "--- 非苹果异常明细 ---"
grep '"node":"mbp"' "$OUT" | grep -o '"failed_launchagents":"[^"]*"' | tr ',' '\n' | grep -v 'com.apple\|"failed\|"$' || true
grep '"type":"linux"' "$OUT" | grep -v '"failed_services":"(none)"' || echo "(Linux 全部正常)"

# ---- 注册表一致性校验（P3）----
if [ -x "$HOME/Project/fleet-ops/tools/check-registry-drift.sh" ]; then
  if "$HOME/Project/fleet-ops/tools/check-registry-drift.sh" >/dev/null 2>&1; then
    echo "注册表一致性: ✅ 一致" >> "$OUT"
  else
    echo "注册表一致性: ⚠️ 存在不一致（详见 check-registry-drift.sh 输出）" >> "$OUT"
  fi
fi

# ---- Prometheus 采集目标漂移检测（P3）----
if [ -x "$HOME/Project/fleet-ops/tools/fleet-targets-drift.sh" ]; then
  DRIFT_OUT=$("$HOME/Project/fleet-ops/tools/fleet-targets-drift.sh" 2>/dev/null || true)
  REMOVED=$(echo "$DRIFT_OUT" | grep -A99 "file_sd 中有但 tailnet 中不存在" | grep -c "⚠️" || true)
  REMOVED_CNT=$(echo "$DRIFT_OUT" | sed -n 's/.*file_sd 中有但 tailnet 中不存在（\([0-9]*\)）.*/\1/p')
  if [ -z "$REMOVED_CNT" ] || [ "$REMOVED_CNT" = "0" ]; then
    echo "采集目标漂移: ✅ file_sd 所有目标都在 tailnet 中" >> "$OUT"
  else
    echo "采集目标漂移: ⚠️ $REMOVED_CNT 个 file_sd 目标不在 tailnet（详见 fleet-targets-drift.sh）" >> "$OUT"
  fi
fi

exit 0
