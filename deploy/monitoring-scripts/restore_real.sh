#!/usr/bin/env bash
# REAL restore drill: restore latest backup into isolated temp dir, start temp Prometheus + Grafana on free ports,
# verify restored series at snapshot maxTime and SQLite integrity, then clean up. Exit non-zero on any failure.
set -uo pipefail
export PATH="/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:${PATH:-}"

BASE="${RESTORE_BASE_DIR:-$HOME/monitoring}"
BD=""
if [ -d "$BASE/backups" ]; then
  BD=$(find "$BASE/backups" -mindepth 1 -maxdepth 1 -type d -name '20*' 2>/dev/null | sort | tail -1)
fi
if [ -z "$BD" ] || [ ! -d "$BD" ]; then
  echo "FAIL: no backup directory under $BASE/backups"
  exit 1
fi

WORK=$(mktemp -d "${TMPDIR:-/tmp}/restore-real.XXXXXX") || exit 1
PROM_PID=""
GF_PID=""
# shellcheck disable=SC2329
cleanup() {
  for pid in $GF_PID $PROM_PID; do
    [ -n "$pid" ] && kill "$pid" 2>/dev/null
  done
  sleep 1
  for pid in $GF_PID $PROM_PID; do
    [ -n "$pid" ] && kill -9 "$pid" 2>/dev/null
  done
  rm -rf "$WORK"
}
trap cleanup EXIT

read -r PROM_PORT GF_PORT < <(python3 -c '
import socket
socks = [socket.socket(), socket.socket()]
for s in socks:
    s.bind(("127.0.0.1", 0))
print(socks[0].getsockname()[1], socks[1].getsockname()[1])
for s in socks:
    s.close()
')

echo "[1] backup: $BD"

# ---------- Prometheus temp instance ----------
mkdir -p "$WORK/snap"
if ! tar xzf "$BD/prometheus-snapshot.tar.gz" -C "$WORK/snap" 2>"$WORK/untar-prom.err"; then
  echo "FAIL: prometheus-snapshot.tar.gz unpack failed: $(cat "$WORK/untar-prom.err")"
  exit 1
fi
SNAP_DIR=$(find "$WORK/snap" -mindepth 1 -maxdepth 1 -type d | head -1)
[ -z "$SNAP_DIR" ] && SNAP_DIR="$WORK/snap"

QTIME=$(python3 - "$SNAP_DIR" <<'PY'
import glob, json, os, sys
mts = []
for p in glob.glob(os.path.join(sys.argv[1], "**", "meta.json"), recursive=True):
    try:
        d = json.load(open(p))
        if d.get("maxTime"):
            mts.append(int(d["maxTime"]))
    except Exception:
        pass
print(int(max(mts) / 1000) - 60 if mts else "")
PY
)
if [ -z "$QTIME" ]; then
  echo "FAIL: no block meta.json maxTime found in restored snapshot"
  exit 1
fi

printf 'global:\n  scrape_interval: 1h\nscrape_configs: []\n' > "$WORK/prom.yml"
T0=$(date +%s)
"$BASE/prometheus/prometheus" --config.file="$WORK/prom.yml" --storage.tsdb.path="$SNAP_DIR" \
  --web.listen-address="127.0.0.1:$PROM_PORT" >"$WORK/prom.log" 2>&1 &
PROM_PID=$!
PROM_H="000"
for _ in $(seq 1 20); do
  PROM_H=$(curl -s -o /dev/null -w "%{http_code}" --max-time 3 "http://127.0.0.1:$PROM_PORT/-/healthy")
  [ "$PROM_H" = "200" ] && break
  sleep 1
done
PROM_Q=$(curl -s -G --max-time 6 "http://127.0.0.1:$PROM_PORT/api/v1/query" \
  --data-urlencode "query=count(up)" --data-urlencode "time=$QTIME")
T1=$(date +%s)
SERIES_N=$(python3 -c '
import json, sys
try:
    d = json.loads(sys.argv[1])
    r = d.get("data", {}).get("result") or []
    print(float(r[0]["value"][1]) if r else 0)
except Exception:
    print(0)
' "$PROM_Q")
PROM_OK=no
if [ "$PROM_H" = "200" ] && python3 -c "import sys; sys.exit(0 if float(sys.argv[1]) > 0 else 1)" "$SERIES_N"; then
  PROM_OK=yes
fi
kill "$PROM_PID" 2>/dev/null
wait "$PROM_PID" 2>/dev/null
PROM_PID=""
echo "[2] prometheus: health=$PROM_H series_count=$SERIES_N qtime=$QTIME rto=$((T1-T0))s prom_ok=$PROM_OK"

if [ "$PROM_OK" != "yes" ]; then
  echo "[5] verdict: prom_ok=no grafana_ok=skipped"
  exit 1
fi

# ---------- Grafana temp instance ----------
mkdir -p "$WORK/gfdata" "$WORK/gflogs" "$WORK/gfplugins"
if ! tar xzf "$BD/grafana.tar.gz" -C "$WORK/gfdata" 2>"$WORK/untar-gf.err"; then
  echo "FAIL: grafana.tar.gz unpack failed: $(cat "$WORK/untar-gf.err")"
  echo "[5] verdict: prom_ok=yes grafana_ok=no"
  exit 1
fi
GF_DB_OK=0
if [ -f "$WORK/gfdata/grafana.db" ] && python3 - "$WORK/gfdata/grafana.db" <<'PY'
import sqlite3, sys
try:
    c = sqlite3.connect("file:" + sys.argv[1] + "?mode=ro", uri=True)
    row = c.execute("PRAGMA integrity_check").fetchone()
    c.close()
    sys.exit(0 if row and row[0] == "ok" else 1)
except Exception:
    sys.exit(1)
PY
then
  GF_DB_OK=1
fi

T2=$(date +%s)
GF_H="000"
GF_LOGIN="000"
if [ "$GF_DB_OK" = "1" ]; then
  GF_PATHS_DATA="$WORK/gfdata" GF_PATHS_LOGS="$WORK/gflogs" GF_PATHS_PLUGINS="$WORK/gfplugins" \
    GF_SERVER_HTTP_ADDR=127.0.0.1 GF_SERVER_HTTP_PORT="$GF_PORT" GF_ANALYTICS_REPORTING_ENABLED=false \
    "$BASE/grafana-12.4.2/bin/grafana" server --homepath "$BASE/grafana-12.4.2" >"$WORK/gf.log" 2>&1 &
  GF_PID=$!
  for _ in $(seq 1 25); do
    GF_H=$(curl -s -o /dev/null -w "%{http_code}" --max-time 3 "http://127.0.0.1:$GF_PORT/api/health")
    [ "$GF_H" = "200" ] && break
    sleep 1
  done
  GF_LOGIN=$(curl -s -o /dev/null -w "%{http_code}" --max-time 5 "http://127.0.0.1:$GF_PORT/login")
fi
T3=$(date +%s)
GF_OK=no
if [ "$GF_DB_OK" = "1" ] && [ "$GF_H" = "200" ] && [ "$GF_LOGIN" = "200" ]; then
  GF_OK=yes
fi
echo "[3] grafana: db_integrity_ok=$GF_DB_OK health=$GF_H login=$GF_LOGIN rto=$((T3-T2))s grafana_ok=$GF_OK"

LOKI_CHUNKS=$(tar tzf "$BD/loki-data.tar.gz" 2>/dev/null | grep -c "/chunks/" || true)
echo "[4] loki chunks entries: $LOKI_CHUNKS"
echo "[5] verdict: prom_ok=$PROM_OK grafana_ok=$GF_OK series_count=$SERIES_N"
[ "$PROM_OK" = "yes" ] && [ "$GF_OK" = "yes" ] && exit 0
exit 1
