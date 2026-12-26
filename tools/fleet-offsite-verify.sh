#!/bin/bash
# fleet-offsite-verify.sh — 异机备份可恢复性验证
#
# 验证 NAS 上的异机备份（TSDB + Grafana）可恢复性。
# 只读验证：不下载完整文件，只做 tar 列表/头部检查。
set -uo pipefail

NAS_HOST="xiamingxing@100.78.228.91"
TSDB_DIR="/volume1/backups/office/prometheus-tsdb"
GRAF_DIR="/volume1/backups/office/grafana-offsite"
LOG="$HOME/.local/state/fleet-ops/offsite-verify.jsonl"
mkdir -p "$(dirname "$LOG")"

ts() { date -u +%Y-%m-%dT%H:%M:%SZ; }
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
TSDB_FILE=$(ssh -o BatchMode=yes -o ConnectTimeout=20 "$NAS_HOST" \
  "ls -t $TSDB_DIR/tsdb-*.tar.gz 2>/dev/null | head -1" 2>/dev/null)
if [ -n "$TSDB_FILE" ]; then
  # 验证 tar 可列出且含 chunks
  chunks=$(ssh -o BatchMode=yes -o ConnectTimeout=20 "$NAS_HOST" \
    "tar tzf $TSDB_FILE 2>/dev/null | grep -c 'chunks/000001'" 2>/dev/null)
  size=$(ssh -o BatchMode=yes -o ConnectTimeout=20 "$NAS_HOST" \
    "stat -c%s $TSDB_FILE 2>/dev/null" 2>/dev/null)
  if [ -n "$chunks" ] && [ "$chunks" -gt 0 ]; then
    record "nas-tsdb" "ok" "$(basename "$TSDB_FILE") $size 字节，$chunks 个 chunks 块"
    ok=$((ok+1))
  else
    record "nas-tsdb" "fail" "$(basename "$TSDB_FILE") tar 列表无 chunks"
    fail=$((fail+1))
  fi
else
  record "nas-tsdb" "fail" "NAS 上未找到 TSDB 备份"
  fail=$((fail+1))
fi

# ---- 2. NAS Grafana 备份 ----
GRAF_FILE=$(ssh -o BatchMode=yes -o ConnectTimeout=20 "$NAS_HOST" \
  "ls -t $GRAF_DIR/grafana-*.db 2>/dev/null | head -1" 2>/dev/null)
if [ -n "$GRAF_FILE" ]; then
  # 验证 SQLite 文件头（只读前 16 字节，不下载完整文件）
  header=$(ssh -o BatchMode=yes -o ConnectTimeout=20 "$NAS_HOST" \
    "head -c 16 $GRAF_FILE 2>/dev/null | od -c | head -1" 2>/dev/null)
  size=$(ssh -o BatchMode=yes -o ConnectTimeout=20 "$NAS_HOST" \
    "stat -c%s $GRAF_FILE 2>/dev/null" 2>/dev/null)
  if echo "$header" | grep -q "S   Q   L   i   t   e"; then
    record "nas-grafana" "ok" "$(basename "$GRAF_FILE") $size 字节，SQLite 文件头有效"
    ok=$((ok+1))
  else
    record "nas-grafana" "fail" "$(basename "$GRAF_FILE") 文件头非 SQLite"
    fail=$((fail+1))
  fi
else
  record "nas-grafana" "fail" "NAS 上未找到 Grafana 备份"
  fail=$((fail+1))
fi

# ---- 3. NAS 备份新鲜度 ----
TSDB_MTIME=$(ssh -o BatchMode=yes -o ConnectTimeout=20 "$NAS_HOST" \
  "stat -c%Y $TSDB_FILE 2>/dev/null" 2>/dev/null)
if [ -n "$TSDB_MTIME" ]; then
  age_h=$(( ($(date +%s) - TSDB_MTIME) / 3600 ))
  if [ "$age_h" -le 48 ]; then
    record "nas-freshness" "ok" "TSDB 备份年龄 ${age_h} 小时（≤48h）"
    ok=$((ok+1))
  else
    record "nas-freshness" "warn" "TSDB 备份年龄 ${age_h} 小时（>48h，可能同步失败）"
    ok=$((ok+1))
  fi
else
  record "nas-freshness" "fail" "无法获取 TSDB 备份时间"
  fail=$((fail+1))
fi

record "summary" "$([ $fail -eq 0 ] && echo ok || echo fail)" "$ok 成功 / $fail 失败"
echo "异机备份验证: $ok 成功 / $fail 失败"
exit $fail
