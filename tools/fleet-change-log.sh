#!/bin/bash
# fleet-change-log.sh — 变更管理台账
#
# 用法：
#   fleet-change-log.sh record <component> <action> <reason> [detail]
#   fleet-change-log.sh snapshot <component>          # 为组件建快照
#   fleet-change-log.sh list [--component X] [--limit N]
#   fleet-change-log.sh rollback <change_id>          # 回滚到快照
#   fleet-change-log.sh diff <component>              # 与最近快照对比
#
# 台账：~/.local/state/fleet-ops/change-log.jsonl
# 快照：~/.local/state/fleet-ops/change-snapshots/<component>/<ts>/
set -uo pipefail

LEDGER="$HOME/.local/state/fleet-ops/change-log.jsonl"
SNAP_DIR="$HOME/.local/state/fleet-ops/change-snapshots"
mkdir -p "$(dirname "$LEDGER")" "$SNAP_DIR"

ts() { date -u +%Y-%m-%dT%H:%M:%SZ; }
ts_compact() { date -u +%Y%m%dT%H%M%SZ; }

# 组件 → 配置路径映射
component_paths() {
  case "$1" in
    grafana-ini)     echo "/opt/homebrew/etc/grafana/grafana.ini" ;;
    grafana-ds)      echo "/opt/homebrew/etc/grafana/provisioning/datasources" ;;
    grafana-alert)   echo "/opt/homebrew/etc/grafana/provisioning/alerting" ;;
    grafana-dash)    echo "/opt/homebrew/etc/grafana/provisioning/dashboards" ;;
    prometheus)      echo "$HOME/monitoring/prometheus-fleet/prometheus.yml" ;;
    prometheus-rules) echo "$HOME/monitoring/prometheus-fleet/rules" ;;
    alertmanager)    echo "REMOTE:genesis-obs-01:/opt/genesis/monitoring/alertmanager-0.28.1.linux-amd64/alertmanager.yml" ;;
    loki)            echo "REMOTE:genesis-obs-01:/opt/genesis/monitoring/loki/loki-config.yml" ;;
    sqlite-backup)   echo "/Library/LaunchDaemons/com.fleetops.sqlite-backup.plist" ;;
    registry)        echo "$HOME/Project/fleet-ops/config/tailscale-service-registry.toml" ;;
    *)               echo "" ;;
  esac
}

# 计算目录/文件的指纹（内容哈希）
fingerprint() {
  local p="$1"
  if [ -d "$p" ]; then
    find "$p" -type f \( -name "*.yml" -o -name "*.yaml" -o -name "*.json" -o -name "*.ini" -o -name "*.toml" \) \
      -exec shasum -a 256 {} + 2>/dev/null | sort | shasum -a 256 | cut -d' ' -f1
  elif [ -f "$p" ]; then
    shasum -a 256 "$p" 2>/dev/null | cut -d' ' -f1
  else
    echo "MISSING"
  fi
}

cmd_record() {
  local component="${1:?component}" action="${2:?action}" reason="${3:?reason}" detail="${4:-}"
  local path fp
  path=$(component_paths "$component")
  fp=""
  [ -n "$path" ] && [ "${path#REMOTE:}" = "$path" ] && fp=$(fingerprint "$path")

  local id
  id="CHG-$(ts_compact)-$(printf '%s' "$component$action$reason" | shasum -a 256 | cut -c1-8)"

  python3 - "$LEDGER" "$id" "$component" "$action" "$reason" "$detail" "$path" "$fp" <<'PY'
import json, sys, os
from datetime import datetime, timezone
ledger, cid, comp, action, reason, detail, path, fp = sys.argv[1:9]
rec = {
    "id": cid,
    "ts": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    "component": comp,
    "action": action,
    "reason": reason,
    "detail": detail,
    "path": path,
    "fingerprint": fp,
    "actor": os.environ.get("USER", "?"),
    "host": os.uname().nodename,
}
with open(ledger, "a", encoding="utf-8") as f:
    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
print(cid)
PY
}

cmd_snapshot() {
  local component="${1:?component}"
  local path dest
  path=$(component_paths "$component")
  [ -z "$path" ] && { echo "未知组件: $component"; exit 2; }

  dest="$SNAP_DIR/$component/$(ts_compact)"
  mkdir -p "$dest" 2>/dev/null || { echo "快照目录创建失败（权限不足）: $dest"; exit 1; }

  if [ "${path#REMOTE:}" != "$path" ]; then
    # 远端：REMOTE:host:path
    local host rpath
    host=$(echo "$path" | cut -d: -f2)
    rpath=$(echo "$path" | cut -d: -f3-)
    scp -q -o BatchMode=yes -o ConnectTimeout=15 "root@$host:$rpath" "$dest/" 2>/dev/null \
      && echo "快照已存: $dest" || { rmdir "$dest" 2>/dev/null || true; echo "远端快照失败"; exit 1; }
  else
    if [ -d "$path" ]; then
      cp -R "$path" "$dest/" 2>/dev/null || { rm -rf "$dest"; echo "快照复制失败: $path"; exit 1; }
    else
      cp "$path" "$dest/" 2>/dev/null || { rm -rf "$dest"; echo "快照复制失败: $path"; exit 1; }
    fi
    [ -e "$dest/$(basename "$path")" ] || { rm -rf "$dest"; echo "快照内容缺失: $path"; exit 1; }
    echo "快照已存: $dest"
  fi

  # 记录快照事件
  cmd_record "$component" "snapshot" "手动快照" "$dest" >/dev/null
}

cmd_list() {
  local component="" limit=20
  while [ $# -gt 0 ]; do
    case "$1" in
      --component) component="$2"; shift 2 ;;
      --limit) limit="$2"; shift 2 ;;
      *) shift ;;
    esac
  done
  [ -f "$LEDGER" ] || { echo "台账为空"; return 0; }
  python3 - "$LEDGER" "$component" "$limit" <<'PY'
import json, sys
ledger, comp, limit = sys.argv[1], sys.argv[2], int(sys.argv[3])
rows = []
for line in open(ledger, encoding="utf-8"):
    line = line.strip()
    if not line: continue
    try: rows.append(json.loads(line))
    except: pass
if comp:
    rows = [r for r in rows if r.get("component") == comp]
rows = rows[-limit:]
print(f"{'ID':<28} {'时间':<21} {'组件':<18} {'动作':<12} 原因")
print("-" * 110)
for r in rows:
    print(f"{r['id']:<28} {r['ts'][:19]:<21} {r['component']:<18} {r['action']:<12} {r['reason'][:40]}")
print(f"\n共 {len(rows)} 条")
PY
}

cmd_diff() {
  local component="${1:?component}"
  local path latest
  path=$(component_paths "$component")
  [ -z "$path" ] && { echo "未知组件"; exit 2; }
  [ "${path#REMOTE:}" != "$path" ] && { echo "远端组件暂不支持 diff"; exit 2; }

  latest=$(ls -dt "$SNAP_DIR/$component"/*/ 2>/dev/null | head -1)
  [ -z "$latest" ] && { echo "无快照，先跑: fleet-change-log.sh snapshot $component"; exit 2; }

  echo "=== 与快照对比: $latest ==="
  base=$(basename "$path")
  if [ -d "$path" ]; then
    diff -ru "$latest/$base" "$path" 2>/dev/null | head -40 || echo "(无差异)"
  else
    diff -u "$latest/$base" "$path" 2>/dev/null | head -40 || echo "(无差异)"
  fi
}

cmd_rollback() {
  local id="${1:?change_id}"
  [ -f "$LEDGER" ] || { echo "台账为空"; exit 2; }
  local rec
  rec=$(python3 - "$LEDGER" "$id" <<'PY'
import json, sys
ledger, cid = sys.argv[1], sys.argv[2]
for line in open(ledger, encoding="utf-8"):
    try:
        r = json.loads(line)
        if r.get("id") == cid:
            print(json.dumps(r))
    except: pass
PY
)
  [ -z "$rec" ] && { echo "未找到变更: $id"; exit 2; }

  local comp detail
  comp=$(echo "$rec" | python3 -c "import json,sys; print(json.load(sys.stdin)['component'])")
  detail=$(echo "$rec" | python3 -c "import json,sys; print(json.load(sys.stdin).get('detail',''))")
  echo "变更: $id"
  echo "组件: $comp"
  echo "详情: $detail"
  echo ""
  echo "⚠️  回滚会覆盖当前配置。先建当前快照？(y/n)"
  read -r ans
  [ "$ans" = "y" ] && cmd_snapshot "$comp" >/dev/null

  local path
  path=$(component_paths "$comp")

  # 回滚前先验证备份可恢复性
  echo ""
  echo "🔍 回滚前验证备份可恢复性..."
  if [ -x "$HOME/Project/fleet-ops/tools/fleet-backup-verify.sh" ]; then
    if "$HOME/Project/fleet-ops/tools/fleet-backup-verify.sh" >/dev/null 2>&1; then
      echo "  ✅ 备份可恢复性验证通过"
    else
      echo "  ⚠️  备份验证有失败项，回滚可能受影响（继续执行）"
    fi
  fi

  if [ -n "$detail" ] && [ -e "$detail" ]; then
    cp -R "$detail"/* "$(dirname "$path")/" 2>/dev/null || cp "$detail" "$path"
    echo "✅ 已从快照恢复: $detail"
    cmd_record "$comp" "rollback" "回滚到 $id" "$detail" >/dev/null
  else
    echo "❌ 快照路径不存在: $detail"
    exit 1
  fi
}

case "${1:-}" in
  record)   shift; cmd_record "$@" ;;
  snapshot) shift; cmd_snapshot "$@" ;;
  list)     shift; cmd_list "$@" ;;
  diff)     shift; cmd_diff "$@" ;;
  rollback) shift; cmd_rollback "$@" ;;
  *)
    sed -n '2,16p' "$0" | sed 's/^# //'
    exit 1
    ;;
esac