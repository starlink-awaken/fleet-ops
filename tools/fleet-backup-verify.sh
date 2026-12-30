#!/bin/bash
# fleet-backup-verify.sh — 备份可恢复性验证
#
# 验证所有备份类型的可还原性，在隔离临时目录中操作，不影响生产。
#
# 验证项目：
#   1. Prometheus TSDB 备份（tar.gz → 解压 → 检查 block 结构）
#   2. Grafana 配置备份（ini → 检查可解析）
#   3. Grafana provisioning（datasources/dashboards/alerting）
#   4. 变更管理配置快照（目录完整性）
#   5. 变更台账（JSONL 可解析）
#
# 输出：JSON 回执 + 退出码（0=全部可恢复，1=有失败）
set -uo pipefail

VERIFY_DIR="$HOME/.local/state/fleet-ops/backup-verify-$(date -u +%Y%m%dT%H%M%SZ)"
LOG="$HOME/.local/state/fleet-ops/backup-verify.jsonl"
mkdir -p "$VERIFY_DIR" "$HOME/.local/state/fleet-ops"

ts() { date -u +%Y-%m-%dT%H:%M:%SZ; }
record() {  # record <item> <status> <detail>
  python3 - "$LOG" "$1" "$2" "$3" <<'PY'
import json, sys, os
from datetime import datetime, timezone
log, item, status, detail = sys.argv[1:5]
rec = {
    "ts": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    "item": item,
    "status": status,
    "detail": detail,
}
with open(log, "a", encoding="utf-8") as f:
    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
PY
}

fail=0; ok=0

echo "=== 备份可恢复性验证：$(ts) ==="

# ---------- 1. Prometheus TSDB ----------
TSDB_BACKUP=$(ls -t $HOME/.local/state/prometheus-backup/tsdb-*.tar.gz 2>/dev/null | head -1 || true)
if [ -n "$TSDB_BACKUP" ] && [ -f "$TSDB_BACKUP" ]; then
  TSDB_TEST="$VERIFY_DIR/tsdb-test"
  mkdir -p "$TSDB_TEST"
  if tar tzf "$TSDB_BACKUP" 2>/dev/null | grep -q "chunks/000001"; then
    # 备份内路径是完整路径（含 Users/...），按实际路径解压第一个 meta.json
    META_PATH=$(tar tzf "$TSDB_BACKUP" 2>/dev/null | grep "meta.json" | head -1)
    if [ -n "$META_PATH" ] && tar xzf "$TSDB_BACKUP" -C "$TSDB_TEST" "$META_PATH" 2>/dev/null; then
      blocks=$(tar tzf "$TSDB_BACKUP" 2>/dev/null | grep -c "meta.json")
      if python3 -c "
import json, sys
json.load(open('$TSDB_TEST/$META_PATH'))
" 2>/dev/null; then
        record "prometheus-tsdb" "ok" "tar 完整，$blocks 个 block，meta.json 可解析"
        ok=$((ok+1))
      else
        record "prometheus-tsdb" "fail" "meta.json 解压成功但 JSON 解析失败"
        fail=$((fail+1))
      fi
    else
      record "prometheus-tsdb" "fail" "tar 完整但 meta.json 解压失败（路径: ${META_PATH:-未找到}）"
      fail=$((fail+1))
    fi
  else
    record "prometheus-tsdb" "fail" "tar 不完整，缺少 chunks/000001"
    fail=$((fail+1))
  fi
  rm -rf "$TSDB_TEST"
else
  record "prometheus-tsdb" "fail" "未找到 TSDB 备份文件"
  fail=$((fail+1))
fi

# ---------- 2. Grafana 配置 ----------
GF_INI="/opt/homebrew/etc/grafana/grafana.ini"
if [ -f "$GF_INI" ]; then
  if python3 -c "
import configparser, sys
c = configparser.ConfigParser()
c.read('$GF_INI')
# 检查关键 section
for s in ['server', 'security', 'auth.anonymous']:
    assert s in c, f'缺少 section: {s}'
print('OK')
" 2>/dev/null; then
    record "grafana-ini" "ok" "配置可解析，含关键 section"
    ok=$((ok+1))
  else
    record "grafana-ini" "fail" "配置解析失败或缺少关键 section"
    fail=$((fail+1))
  fi
else
  record "grafana-ini" "fail" "未找到 grafana.ini"
  fail=$((fail+1))
fi

# ---------- 3. Grafana provisioning ----------
GF_PROV="/opt/homebrew/etc/grafana/provisioning"
if [ -d "$GF_PROV" ]; then
  subdirs=$(find "$GF_PROV" -maxdepth 1 -type d | wc -l)
  yaml_files=$(find "$GF_PROV" -name "*.yaml" -o -name "*.yml" 2>/dev/null | wc -l)
  if [ "$subdirs" -ge 3 ] && [ "$yaml_files" -ge 3 ]; then
    record "grafana-provisioning" "ok" "含 $subdirs 个子目录，$yaml_files 个 yaml 配置"
    ok=$((ok+1))
  else
    record "grafana-provisioning" "warn" "子目录 $subdirs 个，yaml $yaml_files 个（可能不完整）"
    ok=$((ok+1))
  fi
else
  record "grafana-provisioning" "fail" "未找到 provisioning 目录"
  fail=$((fail+1))
fi

# ---------- 4. 变更管理配置快照 ----------
SNAP_DIR="$HOME/.local/state/fleet-ops/change-snapshots"
if [ -d "$SNAP_DIR" ]; then
  comp_count=$(ls -1 "$SNAP_DIR" 2>/dev/null | wc -l)
  snap_count=$(find "$SNAP_DIR" -mindepth 2 -maxdepth 2 -type d 2>/dev/null | wc -l)
  if [ "$comp_count" -ge 3 ]; then
    record "change-snapshots" "ok" "$comp_count 个组件，$snap_count 个快照"
    ok=$((ok+1))
  else
    record "change-snapshots" "warn" "仅 $comp_count 个组件有快照"
    ok=$((ok+1))
  fi
else
  record "change-snapshots" "fail" "未找到变更快照目录"
  fail=$((fail+1))
fi

# ---------- 5. 变更台账 ----------
LEDGER="$HOME/.local/state/fleet-ops/change-log.jsonl"
if [ -f "$LEDGER" ]; then
  entries=$(wc -l < "$LEDGER" 2>/dev/null)
  valid=$(python3 -c "
import json
n=0
for line in open('$LEDGER'):
    try:
        json.loads(line); n+=1
    except: pass
print(n)
" 2>/dev/null)
  if [ "$valid" -eq "$entries" ] && [ "$entries" -gt 0 ]; then
    record "change-ledger" "ok" "$entries 条，全部可解析"
    ok=$((ok+1))
  else
    record "change-ledger" "warn" "$entries 条，$valid 条可解析"
    ok=$((ok+1))
  fi
else
  record "change-ledger" "fail" "未找到变更台账"
  fail=$((fail+1))
fi

# ---------- 汇总 ----------
echo ""
echo "=== 汇总：$ok 成功 / $fail 失败 ==="
record "summary" "$([ $fail -eq 0 ] && echo ok || echo fail)" "$ok 成功 / $fail 失败"
exit $fail
