#!/usr/bin/env bash
set -uo pipefail
export PATH="/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:${PATH:-}"
BASE_DIR="${RESTORE_BASE_DIR:-$HOME/monitoring}"
OUT="$BASE_DIR/restore-drills"
mkdir -p "$OUT"
TS=$(date +%Y%m%d-%H%M%S)
LOG="$OUT/restore-$TS.log"
SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
DRILL_SCRIPT="$SCRIPT_DIR/restore_real.sh"
[ -f "$DRILL_SCRIPT" ] || DRILL_SCRIPT="$BASE_DIR/restore_real.sh"
RESTORE_BASE_DIR="$BASE_DIR" bash "$DRILL_SCRIPT" > "$LOG" 2>&1
rc=$?
verdict=$(grep -o 'prom_ok=[a-z]* grafana_ok=[a-z]*' "$LOG" | tail -1)
python3 - "$TS" "$rc" "$verdict" "$OUT" <<'PY'
import json, sys
ts, rc, verdict, out = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
rec = {"ts": ts, "rc": rc, "verdict": verdict,
       "ok": (rc == 0 and "prom_ok=yes" in verdict and "grafana_ok=yes" in verdict)}
tmp = f"{out}/latest.json.tmp"
with open(f"{out}/restore-{ts}.json", "w") as f:
    json.dump(rec, f, ensure_ascii=False)
with open(tmp, "w") as f:
    json.dump(rec, f, ensure_ascii=False)
import os
os.replace(tmp, f"{out}/latest.json")
print(json.dumps(rec, ensure_ascii=False))
sys.exit(0 if rec["ok"] else 1)
PY
