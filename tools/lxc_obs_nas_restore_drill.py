#!/usr/bin/env python3
"""NAS 上 LXC 观测异地归档的真实恢复演练（每日定时调用，隔离临时目录解包并核验完整性）。

判据（全部满足才 ok=true、退出码 0）：
  1. NAS 上最新 <stamp>.tgz 的 sha256sum -c 校验通过；
  2. configs / grafana / alertmanager 内层包实际解包且文件数均 ≥1；
  3. grafana.db 只读 `PRAGMA integrity_check` 返回 ok（或仅支持头校验环境的 header_ok）；
  4. prometheus-snapshot 内层 wal/chunks/meta.json 成员数 ≥1；
  5. 演练后远端 `/tmp/lxc-bk-restore.*` 临时目录残留数为 0（由独立回读确认，不信脚本自报）。

回执追加到 `<state>/lxc-obs-nas-restore-drill.jsonl`（含失败回执 ok=false）。
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_STATE_DIR = Path.home() / ".local/state/fleet-ops"

REMOTE_DRILL_BASH = r"""#!/bin/bash
set -euo pipefail
BK="$1"
STAMP="$2"
cd "$BK"
sha256sum -c "$STAMP.tgz.sha256" >/dev/null
SHA=$(sha256sum "$STAMP.tgz" | cut -d' ' -f1)

TMPD=$(mktemp -d /tmp/lxc-bk-restore.XXXXXX)
cleanup() {
  case "${TMPD:-}" in
    /tmp/lxc-bk-restore.*) rm -rf "$TMPD" ;;
  esac
}
trap cleanup EXIT

for m in configs.tar.gz grafana.tar.gz alertmanager.tar.gz; do
  mkdir -p "$TMPD/$m.d"
  tar -xzOf "$STAMP.tgz" "./$m" | tar -xz -C "$TMPD/$m.d"
done

CFG_FILES=$(find "$TMPD/configs.tar.gz.d" -type f | wc -l | tr -d ' ')
GRAF_FILES=$(find "$TMPD/grafana.tar.gz.d" -type f | wc -l | tr -d ' ')
AM_FILES=$(find "$TMPD/alertmanager.tar.gz.d" -type f | wc -l | tr -d ' ')

DB=$(find "$TMPD" -name "grafana.db" -type f | head -1)
SQLITE_RES="no_db"
if [ -n "$DB" ] && [ -s "$DB" ]; then
  if command -v python3 >/dev/null 2>&1; then
    SQLITE_RES=$(python3 - "$DB" <<'PYEOF'
import sqlite3, sys
con = sqlite3.connect("file:" + sys.argv[1] + "?mode=ro", uri=True)
row = con.execute("PRAGMA integrity_check").fetchone()
print(row[0] if row else "empty_result")
PYEOF
    )
  else
    HDR=$(dd if="$DB" bs=1 count=15 2>/dev/null)
    if [ "$HDR" = "SQLite format 3" ]; then SQLITE_RES="header_ok"; else SQLITE_RES="bad_header"; fi
  fi
fi

PROM_INNER_COUNT=$(tar -xzOf "$STAMP.tgz" ./prometheus-snapshot.tar.gz | tar tzf - 2>/dev/null | grep -c 'wal\|chunks\|meta.json' || true)

echo "DRILL_JSON_START"
printf '{"stamp":"%s","sha256":"%s","configs_files":%s,"grafana_files":%s,"alertmanager_files":%s,"grafana_db_integrity":"%s","prometheus_snapshot_entries":%s}\n' \
  "$STAMP" "$SHA" "$CFG_FILES" "$GRAF_FILES" "$AM_FILES" "$SQLITE_RES" "$PROM_INNER_COUNT"
echo "DRILL_JSON_END"
"""


def _ssh_base(nas_target: str) -> list[str]:
    return ["ssh", "-F", "/dev/null", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", nas_target]


def _append_receipt(state_dir: Path, rec: dict) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    row = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "drill": "lxc-obs-nas-inner-restore", **rec}
    with (state_dir / "lxc-obs-nas-restore-drill.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def run_drill(state_dir: Path, nas_target: str, rdir: str, ssh_run=None) -> tuple[int, dict]:
    ssh_run = ssh_run or subprocess.run
    ssh = _ssh_base(nas_target)

    ls_cmd = ssh + [f"ls -1 {shlex.quote(rdir)}/*.tgz 2>/dev/null | sort | tail -1"]
    p_ls = ssh_run(ls_cmd, capture_output=True, text=True, timeout=30)
    stamp = Path(p_ls.stdout.strip()).name.removesuffix(".tgz") if p_ls.returncode == 0 else ""
    if not stamp:
        rec = {"ok": False, "error": "NAS 上未找到可用 .tgz 归档或 ssh 失败", "nas_target": nas_target}
        _append_receipt(state_dir, rec)
        return 1, rec

    p = ssh_run(ssh + ["bash", "-s", "--", shlex.quote(rdir), shlex.quote(stamp)],
                input=REMOTE_DRILL_BASH, capture_output=True, text=True, timeout=300)
    data = None
    if p.returncode == 0:
        txt = p.stdout
        s_idx, e_idx = txt.find("DRILL_JSON_START"), txt.find("DRILL_JSON_END")
        if 0 <= s_idx < e_idx:
            try:
                data = json.loads(txt[s_idx + len("DRILL_JSON_START"):e_idx].strip())
            except ValueError:
                data = None

    left = -1
    if data is not None:
        p_l = ssh_run(ssh + ["find /tmp -maxdepth 1 -name 'lxc-bk-restore.*' 2>/dev/null | wc -l"],
                      capture_output=True, text=True, timeout=30)
        try:
            left = int(p_l.stdout.strip())
        except ValueError:
            left = -1

    ok = bool(
        data is not None
        and data.get("stamp") == stamp
        and data.get("configs_files", 0) >= 1
        and data.get("grafana_files", 0) >= 1
        and data.get("alertmanager_files", 0) >= 1
        and data.get("grafana_db_integrity") in ("ok", "header_ok")
        and data.get("prometheus_snapshot_entries", 0) >= 1
        and left == 0
    )
    rec = {
        "stamp": stamp,
        "ok": ok,
        "nas_target": nas_target,
        "sha256": (data or {}).get("sha256"),
        "sha256_verified": data is not None,
        "configs_files": (data or {}).get("configs_files"),
        "grafana_files": (data or {}).get("grafana_files"),
        "alertmanager_files": (data or {}).get("alertmanager_files"),
        "grafana_db_integrity": (data or {}).get("grafana_db_integrity"),
        "prometheus_snapshot_entries": (data or {}).get("prometheus_snapshot_entries"),
        "temp_leftovers": left,
        "temp_cleaned": left == 0,
    }
    if not ok:
        rec["error"] = "恢复演练判据未通过或远端执行失败"
    _append_receipt(state_dir, rec)
    return (0 if ok else 1), rec


def main() -> int:
    ap = argparse.ArgumentParser(description="NAS LXC 异地备份真实恢复演练")
    ap.add_argument("--state-dir", default=os.environ.get("FLEET_OPS_STATE", str(DEFAULT_STATE_DIR)))
    ap.add_argument("--nas-target", default=os.environ.get("LXC_DRILL_NAS_TARGET", "xiamingxing@100.78.228.91"))
    ap.add_argument("--rdir", default=os.environ.get("LXC_DRILL_NAS_DIR", "/home/xiamingxing/backups/lxc-obs-monitoring"))
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    rc, rec = run_drill(Path(args.state_dir), args.nas_target, args.rdir)
    if args.json:
        print(json.dumps(rec, ensure_ascii=False))
    else:
        print(json.dumps(rec, ensure_ascii=False, indent=2))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
