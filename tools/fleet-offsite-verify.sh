#!/bin/bash
# fleet-offsite-verify.sh — 异机备份可恢复性验证
#
# 验证 NAS 上的异机备份（TSDB + Grafana）可恢复性。
# 只读验证：不下载整包到本机，直接在 NAS 远端做 sha256sum/gzip CRC/block 与 SQLite mode=ro integrity_check 校验，并与本机最新 stamp 精确配对。
set -uo pipefail

NAS_HOST="${OFFSITE_NAS_HOST:-xiamingxing@100.78.228.91}"
TSDB_DIR="${OFFSITE_TSDB_DIR:-/volume1/backups/office/prometheus-tsdb}"
GRAF_DIR="${OFFSITE_GRAF_DIR:-/volume1/backups/office/grafana-offsite}"
LOG="${OFFSITE_LOG:-$HOME/.local/state/fleet-ops/offsite-verify.jsonl}"
mkdir -p "$(dirname "$LOG")"

file_size() { stat -f%z "$1" 2>/dev/null || stat -c%s "$1" 2>/dev/null || echo 0; }
sha256_of() {
  if command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$1" 2>/dev/null | awk '{print $1}'
  else
    sha256sum "$1" 2>/dev/null | awk '{print $1}'
  fi
}

record() {
  python3 - "$LOG" "$1" "$2" "$3" <<'PY'
import json, sys
from datetime import datetime, timezone
log, item, status, detail = sys.argv[1:5]
rec = {"ts": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
       "item": item, "status": status, "detail": detail}
with open(log, "a", encoding="utf-8") as f:
    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
PY
}

ok=0; fail=0

# ---- 1. NAS TSDB 备份 ----
# 配对与新鲜度一律按文件名内嵌 stamp 排序，不受补传/ssh-cat 重写 mtime 干扰（2027-01-01 实测补传顶乱 ls -t）
LOCAL_TSDB=$(ls -1 "$HOME"/.local/state/prometheus-backup/tsdb-*.tar.gz 2>/dev/null | sort -r | head -1)
LOCAL_BASE=""
TSDB_FILE=""
if [ -n "$LOCAL_TSDB" ]; then
  LOCAL_BASE=$(basename "$LOCAL_TSDB")
  TSDB_FILE="$TSDB_DIR/$LOCAL_BASE"
fi
REMOTE_LATEST=$(ssh -o BatchMode=yes -o ConnectTimeout=20 "$NAS_HOST" \
  "ls -1 $TSDB_DIR/tsdb-*.tar.gz 2>/dev/null | sort -r | head -1" 2>/dev/null)
if [ -n "$LOCAL_TSDB" ]; then
  remote_size=$(ssh -o BatchMode=yes -o ConnectTimeout=20 "$NAS_HOST" \
    "stat -c%s '$TSDB_FILE' 2>/dev/null" 2>/dev/null)
  local_size=$(file_size "$LOCAL_TSDB")
  case "$remote_size" in ''|*[!0-9]*) remote_size="" ;; esac
  if [ -z "$remote_size" ] || [ "$remote_size" -le 0 ] 2>/dev/null; then
    record "nas-tsdb" "fail" "NAS 缺少与本机最新同名归档 ${LOCAL_BASE}（本机有、NAS 未同步到该 stamp）"
    fail=$((fail+1))
  else
    # tar -tzf 触发 gzip CRC 校验；按 block 分别确认 meta.json、index、chunks 均存在
    verify=$(ssh -o BatchMode=yes -o ConnectTimeout=20 "$NAS_HOST" \
      "python3 -c 'import collections, subprocess, sys; p=sys.argv[1]; r=subprocess.run([\"tar\",\"tzf\",p],capture_output=True,text=True,timeout=900); names=r.stdout.splitlines(); blocks=collections.defaultdict(set); [blocks[n.split(\"/\")[5]].add(n.split(\"/\")[6] if n.count(\"/\")>6 else n.rsplit(\"/\",1)[-1].split(\"/\")[0]) for n in names if n.count(\"/\")>=5 and n.split(\"/\")[5].startswith(\"01\")]; good=[b for b,v in blocks.items() if \"meta.json\" in v and \"index\" in v and \"chunks\" in v]; print(r.returncode, len(blocks), len(good))' '$TSDB_FILE'" 2>/dev/null)
    tar_rc=$(echo "$verify" | awk '{print $1}')
    block_count=$(echo "$verify" | awk '{print $2}')
    good_count=$(echo "$verify" | awk '{print $3}')
    remote_sha=""
    local_sha=""
    sha_match=0
    if [ "$remote_size" = "$local_size" ]; then
      remote_sha=$(ssh -o BatchMode=yes -o ConnectTimeout=20 "$NAS_HOST" \
        "sha256sum '$TSDB_FILE' 2>/dev/null | cut -d' ' -f1" 2>/dev/null)
      local_sha=$(sha256_of "$LOCAL_TSDB")
      if [ ${#remote_sha} -eq 64 ] && [ "$remote_sha" = "$local_sha" ]; then
        sha_match=1
      fi
    fi
    if [ "$remote_size" = "$local_size" ] && [ "$sha_match" = "1" ] && [ "$tar_rc" = "0" ] && [ -n "$block_count" ] && [ "$block_count" -gt 0 ] && [ "$good_count" = "$block_count" ]; then
      record "nas-tsdb" "ok" "$(basename "$TSDB_FILE") local/remote=${local_size} bytes，SHA-256 一致(${remote_sha:0:12})，gzip CRC OK，${good_count}/${block_count} blocks 完整"
      ok=$((ok+1))
    else
      record "nas-tsdb" "fail" "$(basename "$TSDB_FILE") local=${local_size} remote=${remote_size:-unknown} sha_match=${sha_match} tar_rc=${tar_rc:-unknown} complete_blocks=${good_count:-0}/${block_count:-0}"
      fail=$((fail+1))
    fi
  fi
else
  record "nas-tsdb" "fail" "本机未找到 TSDB 备份，无法与 NAS 比对"
  fail=$((fail+1))
fi

# ---- 2. NAS Grafana 备份（按本机 stamp 精确配对；一次只读 SSH 做 integrity_check + 双方 SHA-256）----
LOCAL_GRAF=$(ls -1 "$HOME"/.local/state/grafana-backup/grafana-*.db 2>/dev/null | sort -r | head -1)
if [ -n "$LOCAL_GRAF" ]; then
  LOCAL_GRAF_BASE=$(basename "$LOCAL_GRAF")
  GRAF_FILE="$GRAF_DIR/$LOCAL_GRAF_BASE"
  l_g_size=$(file_size "$LOCAL_GRAF")
  l_g_sha=$(sha256_of "$LOCAL_GRAF")
  graf_check=$(ssh -o BatchMode=yes -o ConnectTimeout=20 "$NAS_HOST" python3 - "$GRAF_FILE" <<'PY'
import hashlib, sqlite3, sys
p = sys.argv[1]
try:
    data = open(p, "rb").read()
except OSError:
    print("MISSING")
    sys.exit(0)
h = hashlib.sha256(data).hexdigest()
try:
    c = sqlite3.connect("file:" + p + "?mode=ro", uri=True)
    chk = c.execute("PRAGMA integrity_check").fetchone()[0]
    c.close()
except Exception:
    print("DB_ERR " + h + " " + str(len(data)))
    sys.exit(0)
print(str(chk) + " " + h + " " + str(len(data)))
PY
  )
  read -r g_chk g_sha g_size <<< "$graf_check"
  if [ "$g_chk" = "ok" ] && [ -n "$l_g_sha" ] && [ "$g_sha" = "$l_g_sha" ] && [ "$g_size" = "$l_g_size" ]; then
    record "nas-grafana" "ok" "$(basename "$GRAF_FILE") ${g_size} 字节，SHA-256 一致(${g_sha:0:12})，SQLite integrity_check=ok"
    ok=$((ok+1))
  else
    record "nas-grafana" "fail" "$(basename "$GRAF_FILE") local_sha=${l_g_sha:0:12} remote=${g_chk:-unknown} remote_sha=${g_sha:0:12} size=${g_size:-unknown}/${l_g_size}"
    fail=$((fail+1))
  fi
else
  record "nas-grafana" "fail" "本机未找到 Grafana 备份，无法与 NAS 比对"
  fail=$((fail+1))
fi

# ---- 3. NAS 备份新鲜度（按文件名 stamp 解析 UTC 时间，不信可被拷贝重盖的 mtime）----
FRESH_EPOCH=$(python3 - "$REMOTE_LATEST" <<'PY'
import datetime, os, re, sys
b = os.path.basename(sys.argv[1] or "")
m = re.match(r"^tsdb-(\d{8}T\d{6}Z)\.tar\.gz$", b)
if not m:
    sys.exit(0)
print(int(datetime.datetime.strptime(m.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=datetime.timezone.utc).timestamp()))
PY
)
if [ -n "$FRESH_EPOCH" ] && [ "$FRESH_EPOCH" -gt 0 ] 2>/dev/null; then
  age_h=$(( ($(date +%s) - FRESH_EPOCH) / 3600 ))
  if [ "$age_h" -le 48 ]; then
    record "nas-freshness" "ok" "TSDB 备份年龄 ${age_h} 小时（≤48h）"
    ok=$((ok+1))
  else
    record "nas-freshness" "warn" "TSDB 备份年龄 ${age_h} 小时（>48h，可能同步失败）"
    ok=$((ok+1))
  fi
else
  record "nas-freshness" "fail" "NAS 最新 TSDB 文件名时间戳无法解析或 NAS 无归档"
  fail=$((fail+1))
fi

record "summary" "$([ $fail -eq 0 ] && echo ok || echo fail)" "$ok 成功 / $fail 失败"
echo "异机备份验证: $ok 成功 / $fail 失败"
exit $fail
