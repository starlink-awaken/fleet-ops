#!/bin/bash
# fleet-guard-watchdog.sh — 守护的守护（P1-3）
#
# 监控自愈守护与关键回执是否正常工作，异常时：
#   1. launchd 守护尝试自动拉起（launchctl kickstart）
#   2. 连续 2 次失败 → 发告警到 alert-sink
#
# 被监控对象：
#   com.local.fleet-net-heal        （每 5 分钟）
#   com.local.fleet-task-audit      （每 30 分钟）
#   com.local.fleet-tailscale-guard （每 5 分钟）
#   com.genesis.grafana-backup      （每日 04:30）
#   sh.brew.grafana                 （常驻）
#   cron 回执新鲜度（无 launchd job，只判新鲜度 + 告警）：
#     i9-forensics-health（每 10 分钟）、monitoring-scripts-drift（每日）、
#     lxc-obs-nas-backup（每日）、tsdb-backup（每日 05:10，TSDB 备份回执）、
#     lxc-nas-restore-drill（每日恢复演练回执）
set -uo pipefail

DRY_RUN=0
SEND_FAIL_COUNT=0
[ "${1:-}" = "--dry-run" ] && DRY_RUN=1
LC_TIMEOUT="${GW_LC_TIMEOUT_SEC:-12}"

# --dry-run 在未显式指定 GW_LOG/GW_STATE 时落临时文件，绝不污染生产回执或删除生产失败计数
DRY_TMP_LOG=""
DRY_TMP_STATE=""
if [ "$DRY_RUN" -eq 1 ]; then
  if [ -z "${GW_LOG+x}" ]; then
    GW_LOG="${TMPDIR:-/tmp}/gw-dryrun-$$.jsonl"
    DRY_TMP_LOG="$GW_LOG"
  fi
  if [ -z "${GW_STATE+x}" ]; then
    GW_STATE="${TMPDIR:-/tmp}/gw-dryrun-state-$$"
    DRY_TMP_STATE="$GW_STATE"
  fi
fi
LAUNCHCTL_BIN="${GW_LAUNCHCTL_BIN:-launchctl}"
CURL_BIN="${GW_CURL_BIN:-curl}"
LOG="${GW_LOG:-$HOME/.local/state/fleet-ops/guard-watchdog.jsonl}"
STATE="${GW_STATE:-$HOME/.local/state/fleet-ops/guard-watchdog.state}"
LOCKDIR="${GW_LOCKDIR:-$HOME/.local/state/fleet-ops/guard-watchdog.lock.d}"
LOCK_MAX_AGE="${GW_LOCK_MAX_AGE:-900}"

# 单实例锁（2026-12-31 加固）：防止 launchd 周期重叠时多实例并发改 STATE/LOG。
# 陈旧锁（默认 >15 分钟）mv 到唯一墓碑后接管，绝不 kill 旧持锁进程。
OWN_LOCK=0
acquire_lock() {
  mkdir -p "$(dirname "$LOCKDIR")" 2>/dev/null || true
  if mkdir "$LOCKDIR" 2>/dev/null; then
    OWN_LOCK=1
    return 0
  fi
  local now mt age tomb
  now=$(date +%s)
  if [ "$(uname -s)" = "Darwin" ]; then
    mt=$(stat -f %m "$LOCKDIR" 2>/dev/null || echo "$now")
  else
    mt=$(stat -c %Y "$LOCKDIR" 2>/dev/null || echo "$now")
  fi
  case "$mt" in ''|*[!0-9]*) mt=$now ;; esac
  age=$((now - mt))
  if [ "$age" -gt "$LOCK_MAX_AGE" ]; then
    tomb="${LOCKDIR}.stale.$$.${age}"
    if mv "$LOCKDIR" "$tomb" 2>/dev/null; then
      rm -rf "$tomb" 2>/dev/null || true
      if mkdir "$LOCKDIR" 2>/dev/null; then
        OWN_LOCK=1
        return 0
      fi
    fi
  fi
  return 1
}

# shellcheck disable=SC2329  # 由 EXIT trap 回调
on_exit() {
  local rc=$?
  if [ "$OWN_LOCK" -eq 1 ]; then
    rm -rf "$LOCKDIR" 2>/dev/null || true
  fi
  if [ -n "$DRY_TMP_LOG" ]; then
    rm -f "$DRY_TMP_LOG" 2>/dev/null || true
  fi
  if [ -n "$DRY_TMP_STATE" ]; then
    rm -f "$DRY_TMP_STATE" 2>/dev/null || true
  fi
  return "$rc"
}
trap on_exit EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

if ! acquire_lock; then
  echo "guard-watchdog: 上一轮仍在运行，跳过本次重叠触发 (skip)"
  exit 0
fi

# 纯 bash 有界执行（看门狗用 /bin/sleep 防 PATH 测试桩干扰，超时写标记文件判 124）
run_capped() {
  local _cap_s="$1"; shift
  local _flag _out
  _flag="$(mktemp "${TMPDIR:-/tmp}/gw-cap.XXXXXX")" || return 1
  _out="$(mktemp "${TMPDIR:-/tmp}/gw-out.XXXXXX")" || { /bin/rm -f "$_flag"; return 1; }
  (
    ( exec "$@" <&3 3>&- >"$_out" 2>&1 ) &
    _pid=$!
    (
      /bin/sleep "$_cap_s"
      if kill -0 "$_pid" 2>/dev/null; then
        printf '1\n' > "$_flag" 2>/dev/null || true
        kill -TERM "$_pid" 2>/dev/null
        /bin/sleep 2
        kill -KILL "$_pid" 2>/dev/null || true
      fi
    ) >/dev/null 2>&1 &
    _watch=$!
    wait "$_pid" 2>/dev/null
    _rc=$?
    kill -TERM "$_watch" 2>/dev/null
    wait "$_watch" 2>/dev/null
    if [ -s "$_flag" ]; then
      /bin/rm -f "$_flag" "$_out"
      exit 124
    fi
    cat "$_out" 2>/dev/null
    /bin/rm -f "$_flag" "$_out"
    exit "$_rc"
  ) 3<&0
}

lc_call() {
  local cap="$1"; shift
  run_capped "$cap" "$LAUNCHCTL_BIN" "$@" 2>/dev/null
}

# 状态文件原子读写（与 STATE 同目录 mktemp 后 rename，单实例锁内无并发）
clear_fail_count() {
  local name="$1" stmp
  [ -f "$STATE" ] || return 0
  stmp=$(mktemp "${STATE}.tmp.XXXXXX" 2>/dev/null) || return 0
  grep -v "^$name=" "$STATE" > "$stmp" 2>/dev/null || true
  mv -f "$stmp" "$STATE"
}

bump_fail_count() {
  local name="$1" stmp fails
  fails=$(grep "^$name=" "$STATE" 2>/dev/null | head -1 | cut -d= -f2 || true)
  case "$fails" in ''|*[!0-9]*) fails=0 ;; esac
  fails=$((fails + 1))
  stmp=$(mktemp "${STATE}.tmp.XXXXXX") || { echo "$fails"; return; }
  grep -v "^$name=" "$STATE" > "$stmp" 2>/dev/null || true
  printf '%s=%s\n' "$name" "$fails" >> "$stmp"
  mv -f "$stmp" "$STATE"
  echo "$fails"
}

mkdir -p "$(dirname "$LOG")"
ts() { date -u +%Y-%m-%dT%H:%M:%SZ; }
emit() { local extra=""; [ "$DRY_RUN" -eq 1 ] && extra=',"dry_run":true'; echo "{\"ts\":\"$(ts)\",$2$extra}" >> "$LOG"; }

# 判据：最近一次产出时间距现在不超过 (周期 × 3)
MAX_AGE_NETHEAL=1200      # 20 分钟（周期 5 分钟）
MAX_AGE_TASKAUDIT=6000    # 100 分钟（周期 30 分钟）
MAX_AGE_TSGUARD=1200      # 20 分钟
MAX_AGE_BACKUP=108000     # 30 小时（周期 24 小时，容忍一次漏跑）
MAX_AGE_I9FORENSICS=1800  # 30 分钟（周期 10 分钟 ×3）

age_of() {
  local f="$1"
  [ -f "$f" ] || { echo 999999; return; }
  local line last
  line=$(grep -E '"(ts|checked_at)"' "$f" 2>/dev/null | tail -n 1)
  last=$(printf '%s\n' "$line" | sed -n 's/.*"ts"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')
  [ -z "$last" ] && last=$(printf '%s\n' "$line" | sed -n 's/.*"checked_at"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')
  [ -z "$last" ] && { echo 999999; return; }
  local t
  t=$(python3 -c "
from datetime import datetime, timezone
import sys
raw = sys.argv[1].strip()
try:
    dt = datetime.fromisoformat(raw.replace('Z', '+00:00'))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    print(int(dt.timestamp()))
except ValueError:
    for fmt in ('%Y%m%dT%H%M%SZ',):
        try:
            print(int(datetime.strptime(raw, fmt).replace(tzinfo=timezone.utc).timestamp())); break
        except ValueError:
            pass
" "$last" 2>/dev/null)
  [ -z "$t" ] && { echo 999999; return; }
  echo $(( $(date +%s) - t ))
}

# 语义轮校验：最后一轮（最新 ts 分组；尾部 _alert 独占分组时回退尾部真实节点行）不能是 discover_empty / skip_round / checked=0 空转轮。
# 防止「回执时间戳很新、但每轮都在跳过或零检查」仍被判 ok。
round_semantic_ok() {
  local file="$1"
  [ -f "$file" ] || return 1
  python3 - "$file" <<'PYEOF'
import json, sys
lines = open(sys.argv[1], errors="ignore").read().splitlines()[-300:]
parsed = []
for l in lines:
    try:
        obj = json.loads(l)
        if isinstance(obj, dict) and "ts" in obj:
            parsed.append(obj)
    except Exception:
        pass
if not parsed:
    sys.exit(1)
last_ts = max(str(o.get("ts")) for o in parsed)
last_group = [o for o in parsed if str(o.get("ts")) == last_ts]
for o in last_group:
    if str(o.get("status") or "") == "discover_empty" or str(o.get("action") or "") == "skip_round":
        sys.exit(1)
for s in last_group:
    if str(s.get("node")) == "_summary":
        c = s.get("checked")
        if c is not None:
            try:
                if int(c) == 0:
                    sys.exit(1)
            except Exception:
                pass
summ_rows = [s for s in parsed if str(s.get("node")) == "_summary"]
if summ_rows and summ_rows[-1].get("checked") is not None:
    try:
        if int(summ_rows[-1]["checked"]) == 0:
            sys.exit(1)
    except Exception:
        pass
work_rows = [o for o in last_group if str(o.get("node")) not in ("_guard", "_summary", "_alert", "_resolve")]
if not work_rows:
    # 尾部 _alert 等元行时间戳略晚独占 max(ts) 分组时，回看尾部真实节点行兜底（不误判健康轮为空轮）
    work_rows = [o for o in parsed[-60:] if str(o.get("node")) not in ("_guard", "_summary", "_alert", "_resolve") and str(o.get("node") or "") != ""]
if not work_rows:
    sys.exit(1)
sys.exit(0)
PYEOF
}

# item=summary 型回执（backup-verify.jsonl / offsite-verify.jsonl）：最后一条有效记录必须是 item=summary、
# status=ok、summary 自身 ts 在 maxage 内（防半途中断后只剩新 item 行而 summary 是旧的）。文件 mtime 不能代表成功。
item_summary_semantic_ok() {
  local file="$1" maxage="$2"
  [ -f "$file" ] || return 1
  python3 - "$file" "$maxage" <<'PYIS'
import datetime, json, sys, time
try:
    lines = open(sys.argv[1], encoding="utf-8", errors="ignore").read().splitlines()[-200:]
except OSError:
    sys.exit(1)
maxage = float(sys.argv[2])
parsed = []
for l in lines:
    if not l.strip():
        continue
    try:
        o = json.loads(l)
    except Exception:
        continue
    if isinstance(o, dict):
        parsed.append(o)
if not parsed or parsed[-1].get("item") != "summary":
    sys.exit(1)
s = parsed[-1]
if str(s.get("status") or "") != "ok" or s.get("ok") is False:
    sys.exit(1)
raw = str(s.get("ts") or "").strip()
ep = None
try:
    ep = datetime.datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
except ValueError:
    try:
        ep = datetime.datetime.strptime(raw, "%Y%m%dT%H%M%SZ").replace(tzinfo=datetime.timezone.utc).timestamp()
    except ValueError:
        sys.exit(1)
now = time.time()
if ep > now + 300 or (now - ep) > maxage:
    sys.exit(1)
sys.exit(0)
PYIS
}

# Grafana 备份回执（backup.jsonl）：最新一条须 db_bytes>0 且 ds_rows>=1（防空库/0 行备份仅 mtime 新即判绿）
grafana_db_semantic_ok() {
  local file="$1"
  [ -f "$file" ] || return 1
  python3 - "$file" <<'PYGD'
import json, sys
lines = open(sys.argv[1], encoding="utf-8", errors="ignore").read().splitlines()[-50:]
found = None
for l in reversed(lines):
    try:
        o = json.loads(l)
    except Exception:
        continue
    if isinstance(o, dict):
        found = o
        break
if found is None:
    sys.exit(1)
try:
    if float(found.get("db_bytes") or 0) <= 0 or int(found.get("ds_rows") or 0) < 1:
        sys.exit(1)
except Exception:
    sys.exit(1)
sys.exit(0)
PYGD
}

check() {
  local name="$1" file="$2" maxage="$3" label="$4" mode="${5:-age}"
  local age sem_ok=1
  age=$(age_of "$file")
  if [ "$mode" = "round" ]; then
    round_semantic_ok "$file" || sem_ok=0
  elif [ "$mode" = "item_summary" ]; then
    item_summary_semantic_ok "$file" "$maxage" || sem_ok=0
  elif [ "$mode" = "grafana_db" ]; then
    grafana_db_semantic_ok "$file" || sem_ok=0
  fi

  if [ "$age" -le "$maxage" ] && [ "$sem_ok" -eq 1 ]; then
    emit "$name" "\"node\":\"$name\",\"status\":\"ok\",\"age_sec\":$age,\"sem_ok\":1"
    clear_fail_count "$name"
    return 0
  fi

  # 陈旧或空转轮 → 记失败计数并尝试 kickstart
  local fails=0
  fails=$(bump_fail_count "$name")

  if [ "$DRY_RUN" -eq 1 ]; then
    emit "$name" "\"node\":\"$name\",\"status\":\"would_recover\",\"age\":$age,\"sem_ok\":$sem_ok,\"fails\":$fails"
    return 1
  fi

  lc_call "$LC_TIMEOUT" kickstart -k "gui/$(id -u)/$label" || \
    lc_call "$LC_TIMEOUT" kickstart "gui/$(id -u)/$label" || true
  sleep 8

  # 复查
  local age2 sem2=1
  age2=$(age_of "$file")
  if [ "$mode" = "round" ]; then
    round_semantic_ok "$file" || sem2=0
  elif [ "$mode" = "item_summary" ]; then
    item_summary_semantic_ok "$file" "$maxage" || sem2=0
  elif [ "$mode" = "grafana_db" ]; then
    grafana_db_semantic_ok "$file" || sem2=0
  fi
  if [ "$age2" -le "$maxage" ] && [ "$sem2" -eq 1 ]; then
    emit "$name" "\"node\":\"$name\",\"status\":\"recovered\",\"age_before\":$age,\"age_after\":$age2"
    clear_fail_count "$name"
    return 1
  fi

  # 仍未恢复
  if [ "$fails" -ge 2 ]; then
    emit "$name" "\"node\":\"$name\",\"status\":\"alerting\",\"consecutive_fails\":$fails,\"age\":$age,\"sem_ok\":$sem2"
    send_alert "$name" "$age" "$sem2"
  else
    emit "$name" "\"node\":\"$name\",\"status\":\"stale\",\"age\":$age,\"fails\":$fails,\"sem_ok\":$sem2"
  fi
  return 2
}

# cron 驱动的回执（无 launchd job 可 kickstart）：判新鲜度 + 结果语义（ok=false、status=failed/error/dry-run-ok 或 dry_run=true 均算语义失败），连续 2 次异常才告警。
# 支持回执行以 "ts" 或 "checked_at" 作为时间戳字段。
check_cron_receipt() {
  local name="$1" file="$2" maxage="$3" mode="${4:-receipt}" age fails sem
  age=$(age_of "$file")
  sem=$(python3 - "$file" "$mode" <<'PYEOF'
import json, sys
try:
    lines = open(sys.argv[1], errors="ignore").read().splitlines()
except OSError:
    lines = []
mode = sys.argv[2] if len(sys.argv) > 2 else "receipt"
found = None
for line in reversed(lines[-50:]):
    try:
        obj = json.loads(line)
    except Exception:
        continue
    if isinstance(obj, dict):
        found = obj
        break
bad_status = ("failed", "error", "dry-run-ok")
bad = False
if mode == "drift":
    bad = (found is None) or bool(found.get("drifted"))
elif mode == "i9forensics":
    if found is None:
        bad = True
    elif found.get("i9_reachable") is False and str(found.get("verdict") or "") == "i9-unreachable":
        bad = False
    elif found.get("ok") is False or found.get("dry_run") is True:
        bad = True
    elif str(found.get("status") or "") in bad_status:
        bad = True
elif mode == "verify":
    bad = (found is None) or (str(found.get("verify") or "") != "ok")
elif found is not None:
    if found.get("ok") is False or found.get("dry_run") is True:
        bad = True
    elif str(found.get("status") or "") in bad_status:
        bad = True
print(0 if bad else 1)
PYEOF
)
  [ -z "$sem" ] && sem=1

  if [ "$age" -le "$maxage" ] && [ "$sem" -eq 1 ]; then
    emit "$name" "\"node\":\"$name\",\"status\":\"ok\",\"age_sec\":$age,\"sem_ok\":1"
    clear_fail_count "$name"
    return 0
  fi

  fails=$(bump_fail_count "$name")

  if [ "$DRY_RUN" -eq 1 ]; then
    emit "$name" "\"node\":\"$name\",\"status\":\"would_alert\",\"age\":$age,\"sem_ok\":$sem,\"fails\":$fails"
    return 1
  fi

  if [ "$fails" -ge 2 ]; then
    emit "$name" "\"node\":\"$name\",\"status\":\"alerting\",\"consecutive_fails\":$fails,\"age\":$age,\"sem_ok\":$sem"
    send_alert "$name" "$age"
  else
    emit "$name" "\"node\":\"$name\",\"status\":\"stale\",\"age\":$age,\"sem_ok\":$sem,\"fails\":$fails"
  fi
  return 2
}

send_alert() {
  local name="$1" age="$2" sem_ok="${3:-1}"
  [ "$DRY_RUN" -eq 1 ] && return 0
  local cd_file="${GW_NOTIFY_COOLDOWN_FILE:-${STATE}.notify-cooldown}"
  local cd_sec="${GW_NOTIFY_COOLDOWN_SEC:-3600}"
  case "$cd_sec" in ''|*[!0-9]*) cd_sec=3600 ;; esac
  # 发送节流：仅按「上次成功送达时间」冷却同一告警名，防止绕过 AM 后对同一故障每 10 分钟重复推手机。
  # 冷却文件不可读/损坏时按未发送处理(fail-open 发送)，绝不因节流文件故障吞掉告警。
  if python3 - "$cd_file" "$name" "$cd_sec" <<'PYCD'
import json, sys, time
try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
    last = float(data.get(sys.argv[2], 0) or 0)
    sys.exit(0 if (time.time() - last) < float(sys.argv[3]) else 1)
except Exception:
    sys.exit(1)
PYCD
  then
    emit "$name" '"node":"'"$name"'","alert":"cooldown_skip","cooldown_sec":'"$cd_sec"
    return 0
  fi
  local sink="${GW_SINK_URL:-http://genesis-alert-sink.starling-lungfish.ts.net:9099/alert}"
  local now end summary
  now=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  end=$(date -u -v+30M +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -d "+30 minutes" +%Y-%m-%dT%H:%M:%SZ)
  if [ "$sem_ok" = "0" ]; then
    summary="自愈守护回执结果异常（未通过结果校验）：${name}（age=${age}s）"
  else
    summary="自愈守护检查未通过或超龄未产出：${name}（age=${age}s）"
  fi
  local payload http_code rc
  payload=$(python3 -c 'import json,sys; print(json.dumps([{"labels":{"alertname":"GuardWatchdogStale","instance":sys.argv[1],"severity":"warning","team":"observability","source":"guard-watchdog"},"annotations":{"summary":sys.argv[2]},"startsAt":sys.argv[3],"endsAt":sys.argv[4]}], ensure_ascii=False))' "$name" "$summary" "$now" "$end" 2>/dev/null) || payload=""
  [ -z "$payload" ] && payload=$(printf '[{"labels":{"alertname":"GuardWatchdogStale","instance":"%s","severity":"warning","team":"observability","source":"guard-watchdog"},"annotations":{"summary":"guard-watchdog alert: %s"}}]' "$name" "$name")
  http_code=$("$CURL_BIN" -s -o /dev/null -w '%{http_code}' --noproxy '*' -m 10 -X POST -H "Content-Type: application/json" -d "$payload" "$sink" 2>/dev/null) && rc=0 || rc=$?
  case "$http_code" in
    2??) [ "$rc" = "0" ] && python3 - "$cd_file" "$name" <<'PYCDW'
import json, os, sys, tempfile
p, key = sys.argv[1], sys.argv[2]
try:
    d = json.load(open(p, encoding="utf-8"))
    if not isinstance(d, dict):
        d = {}
except Exception:
    d = {}
d[key] = __import__("time").time()
try:
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(p)) or ".")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(d, f)
    os.replace(tmp, p)
except Exception:
    pass
PYCDW
      emit "$name" '"node":"'"$name"'","alert":"sent","http_code":'"$http_code" && return 0 ;;
  esac
  emit "$name" '"node":"'"$name"'","alert":"failed","http_code":"'"${http_code:-000}"'","rc":'"$rc"
  SEND_FAIL_COUNT=$((SEND_FAIL_COUNT+1))
  logger -t guard-watchdog "ERR send_alert failed for $name http=${http_code:-000} rc=$rc" 2>/dev/null || true
  return 1
}

# ---- 常驻服务检查 ----
check_service() {
  local label="$1" name="$2" lout
  lout=$(lc_call "$LC_TIMEOUT" list || true)
  if grep -q "$label" <<<"$lout"; then
    emit "$name" "\"node\":\"$name\",\"status\":\"running\""
  elif [ "$DRY_RUN" -eq 1 ]; then
    emit "$name" "\"node\":\"$name\",\"status\":\"would_recover\""
  else
    lc_call "$LC_TIMEOUT" kickstart -k "gui/$(id -u)/$label" || \
      lc_call "$LC_TIMEOUT" kickstart "gui/$(id -u)/$label" || true
    sleep 6
    lout=$(lc_call "$LC_TIMEOUT" list || true)
    if grep -q "$label" <<<"$lout"; then
      emit "$name" "\"node\":\"$name\",\"status\":\"recovered\""
    else
      emit "$name" "\"node\":\"$name\",\"status\":\"down\""
      send_alert "$name" 999999
    fi
  fi
}

# ---- 本机 tailscale 健康（连续 _guard 检测）----
# 防呆记录（discover_empty）说明 tailscale status 无响应；偶发=DERP 抖动，
# 连续多轮=本机 tailscale 本身故障。判据：最近 30 分钟内 _guard 行数 ≥ 3。
check_tailscale_health() {
  local recent
  recent=$(tail -100 "$HOME/.local/state/fleet-ops/net-heal.jsonl" 2>/dev/null | grep -c '"node":"_guard"' || true)
  recent=$(printf '%s' "$recent" | tr -dc '0-9')
  [ -z "$recent" ] && recent=0
  if [ "$recent" -eq 0 ]; then
    emit "ts-health" '"node":"ts-health","status":"ok","note":"无 _guard 记录，tailscale 正常"'
  elif [ "$recent" -lt 3 ]; then
    emit "ts-health" "\"node\":\"ts-health\",\"status\":\"jitter\",\"guard_rounds\":$recent,\"note\":\"DERP 抖动（<$recent 轮），可接受\""
  else
    emit "ts-health" "\"node\":\"ts-health\",\"status\":\"alerting\",\"guard_rounds\":$recent,\"note\":\"连续 $recent 轮 discover_empty，本机 tailscale 可疑\""
    send_alert "tailscale-health" "$recent"
  fi
}

# ---- 执行 ----
[ -f "$STATE" ] || : > "$STATE"

CHECKED_COUNT=0
run_check() { check "$@"; CHECKED_COUNT=$((CHECKED_COUNT+1)); }
run_check "net-heal"     "$HOME/.local/state/fleet-ops/net-heal.jsonl"      "$MAX_AGE_NETHEAL"   "com.local.fleet-net-heal" round
run_check "task-audit"   "$HOME/.local/state/fleet-ops/task-audit.jsonl"    "$MAX_AGE_TASKAUDIT" "com.local.fleet-task-audit"
run_check "ts-guard"     "$HOME/.local/state/fleet-ops/tailscale-guard.jsonl" "$MAX_AGE_TSGUARD" "com.local.fleet-tailscale-guard" round
run_check "grafana-backup" "$HOME/.local/state/grafana-backup/backup.jsonl" "$MAX_AGE_BACKUP"    "com.genesis.grafana-backup" grafana_db
run_check "backup-verify" "$HOME/.local/state/fleet-ops/backup-verify.jsonl" "$MAX_AGE_BACKUP"  "com.genesis.backup-verify" item_summary
run_check "offsite-verify" "$HOME/.local/state/fleet-ops/offsite-verify.jsonl" "$MAX_AGE_BACKUP" "com.genesis.offsite-verify" item_summary
CHECKED_COUNT=$((CHECKED_COUNT+1)); check_cron_receipt "i9-forensics-health" "$HOME/.local/state/fleet-ops/i9-forensics-health.jsonl" "$MAX_AGE_I9FORENSICS" i9forensics
CHECKED_COUNT=$((CHECKED_COUNT+1)); check_cron_receipt "scripts-drift" "$HOME/.local/state/fleet-ops/monitoring-scripts-drift.jsonl" "$MAX_AGE_BACKUP" drift
CHECKED_COUNT=$((CHECKED_COUNT+1)); check_cron_receipt "lxc-nas-backup" "$HOME/.local/state/fleet-ops/lxc-obs-nas-backup.jsonl" "$MAX_AGE_BACKUP"
CHECKED_COUNT=$((CHECKED_COUNT+1)); check_cron_receipt "tsdb-backup" "$HOME/.local/state/prometheus-backup/backup.jsonl" "$MAX_AGE_BACKUP" verify
CHECKED_COUNT=$((CHECKED_COUNT+1)); check_cron_receipt "lxc-nas-restore-drill" "$HOME/.local/state/fleet-ops/lxc-obs-nas-restore-drill.jsonl" "$MAX_AGE_BACKUP"
CHECKED_COUNT=$((CHECKED_COUNT+1)); check_service "sh.brew.grafana" "grafana"
CHECKED_COUNT=$((CHECKED_COUNT+1)); check_tailscale_health

echo "{\"ts\":\"$(ts)\",\"node\":\"_summary\",\"checked\":$CHECKED_COUNT,\"send_alert_failed\":$SEND_FAIL_COUNT}" >> "$LOG"
echo "guard-watchdog: $CHECKED_COUNT 项检查完成$([ "$DRY_RUN" -eq 1 ] && echo ' (dry-run)')"
exit 0