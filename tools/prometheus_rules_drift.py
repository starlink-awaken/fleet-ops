#!/usr/bin/env python3
"""只读核对仓内 deploy/prometheus-rules/ 快照与线上 *.rules.yml 文件 SHA-256 是否一致。

退出码 0：全部一致且无多余/缺失 .rules.yml；1：存在漂移或线上目录不可读。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SNAP_DIR = ROOT / "deploy" / "prometheus-rules"
DEFAULT_LIVE_DIR = Path.home() / "monitoring/prometheus-fleet/rules"


def _sha(p: Path) -> str:
    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError:
        return "MISSING"


def check(rules_dir: Path) -> dict:
    snap = {p.name: _sha(p) for p in sorted(SNAP_DIR.glob("*.rules.yml")) if p.is_file()}
    issues: list[dict] = []
    if not snap:
        issues.append({"type": "empty_snapshot", "dir": str(SNAP_DIR)})
    live = {p.name: _sha(p) for p in rules_dir.glob("*.rules.yml") if p.is_file()} if rules_dir.is_dir() else {}
    if not rules_dir.is_dir():
        issues.append({"type": "missing_rules_dir", "dir": str(rules_dir)})
    for name, sha in snap.items():
        actual = live.get(name)
        if actual is None:
            issues.append({"type": "missing_live", "file": name})
        elif actual != sha:
            issues.append({"type": "hash_mismatch", "file": name, "expected": sha, "actual": actual})
    for name in sorted(set(live) - set(snap)):
        issues.append({"type": "untracked_live", "file": name})
    return {"ok": not issues, "snapshot_count": len(snap), "live_count": len(live), "issues": issues}


def main() -> int:
    ap = argparse.ArgumentParser(description="核对告警规则快照与线上 *.rules.yml 漂移")
    ap.add_argument("--rules-dir", default=os.environ.get("PROM_RULES_DIR", str(DEFAULT_LIVE_DIR)))
    args = ap.parse_args()
    res = check(Path(args.rules_dir))
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
