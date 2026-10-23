#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""按 config/logs.toml 轮转本机日志(copytruncate + gzip)。每天由 launchd 调用一次。

  rotate_logs.py            执行
  rotate_logs.py --dry-run  只列出会轮转哪些文件
"""
from __future__ import annotations

import argparse
import glob
import gzip
import os
import shutil
import sys
from pathlib import Path

import heartbeat
from fleetlib import CONFIG, load_toml, local_host_id


def rotate(path: Path, max_bytes: int, keep: int) -> bool:
    """超过阈值则轮转,返回是否轮转了。.1.gz 最新,.keep.gz 最旧(被丢弃)。"""
    try:
        if path.stat().st_size <= max_bytes:
            return False
    except OSError:
        return False
    oldest = path.with_name(f"{path.name}.{keep}.gz")
    oldest.unlink(missing_ok=True)
    for i in range(keep - 1, 0, -1):
        src = path.with_name(f"{path.name}.{i}.gz")
        if src.exists():
            src.rename(path.with_name(f"{path.name}.{i + 1}.gz"))
    tmp = path.with_name(f"{path.name}.1.gz.tmp")
    with open(path, "rb") as fin, gzip.open(tmp, "wb") as fout:
        shutil.copyfileobj(fin, fout)
    tmp.replace(path.with_name(f"{path.name}.1.gz"))
    with open(path, "r+b") as fh:  # copytruncate:持有者继续写同一个文件
        fh.truncate(0)
    return True


def targets(entries: list[dict], me: str | None) -> list[Path]:
    out: list[Path] = []
    for e in entries:
        if e.get("host") != me:
            continue
        for pattern in e["paths"]:
            for f in sorted(glob.glob(os.path.expanduser(pattern))):
                # 已经是轮转产物的不再处理
                if not f.endswith(".gz") and ".gz." not in f and os.path.isfile(f):
                    out.append(Path(f))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    cfg = load_toml(CONFIG / "logs.toml")
    d = cfg.get("defaults", {})
    max_bytes, keep = int(d.get("max_mb", 5) * 1024 * 1024), int(d.get("keep", 3))
    me = local_host_id()
    if me is None:
        print("本机身份未知", file=sys.stderr)
        return 2
    rotated = 0
    for f in targets(cfg["log"], me):
        size = f.stat().st_size
        if size <= max_bytes:
            continue
        print(f"{'将轮转' if a.dry_run else '轮转'} {f} ({size / 1024 / 1024:.1f}MB)")
        if not a.dry_run and rotate(f, max_bytes, keep):
            rotated += 1
    if not a.dry_run:
        heartbeat.beat("logrotate")
    print(f"完成: 轮转 {rotated} 个文件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
