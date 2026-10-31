#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""magpie providers.json 变更审计:快照 sha256,变了就 notify 告警。

  magpie_audit.py [--notify]

治理背景:multi-master 同步下 providers 曾被他机覆盖(2026-10-28)。
本脚本只做审计不做控制:任何非预期变更当天可见,人工决定是否 magpie restore。
首次运行只建立基线,不告警。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import notify  # noqa: E402
from fleetlib import state_dir  # noqa: E402

PROVIDERS = Path.home() / ".config/magpie/providers.json"
SNAP = state_dir() / "magpie-providers.sha256"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--notify", action="store_true")
    args = ap.parse_args()

    if not PROVIDERS.exists():
        print(json.dumps({"status": "missing", "path": str(PROVIDERS)}))
        return 1
    digest = hashlib.sha256(PROVIDERS.read_bytes()).hexdigest()
    prev = SNAP.read_text().strip() if SNAP.exists() else None

    if prev is None:
        SNAP.write_text(digest + "\n")
        print(json.dumps({"status": "baseline", "sha256": digest[:16]}))
        return 0
    if prev == digest:
        print(json.dumps({"status": "clean", "sha256": digest[:16]}))
        return 0

    SNAP.write_text(digest + "\n")
    when = datetime.now(timezone.utc).isoformat(timespec="seconds")
    record = {"status": "changed", "sha256": digest[:16], "prev": prev[:16],
              "at": when, "size": PROVIDERS.stat().st_size}
    print(json.dumps(record, ensure_ascii=False))
    if args.notify:
        notify.send("magpie-audit", "providers-change", "warn",
                    f"sha256 {prev[:8]}→{digest[:8]},大小 {record['size']}B;"
                    f"非本人编辑请 magpie restore 检查")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
