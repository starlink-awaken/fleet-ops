#!/usr/bin/env python3
"""原地保留尾部的日志大小截断工具（适配 cron `>>` 与 launchd 长驻日志 fd）。

为什么不 mv 改名再新建：
  launchd `StandardOutPath` / 长驻进程持有的 fd 指向原 inode，mv 改名后仍继续往旧文件写，
  新文件反而是空的、原 inode 永远不被释放。原地 r+b 重写尾部 + truncate 保持原 inode 不变。

为什么不直接 truncate(0)：
  排障与审计常需要最近一段日志；保留最后 keep_bytes 写入原文件头并落一份 <name>.1 快照，
  始终只有 1 个 .1 备份，不会无限累积。

安全边界：
  - 只处理普通文件，跳过符号链接与非普通文件；忽略 .1/.old/.gz/.tmp 结尾的备份临时文件。
  - 用 flock 防止多个 rotator 实例并发互相截断。
  - --dry-run 只报告将处理哪些文件，零写入。
"""
from __future__ import annotations

import argparse
import fcntl
import os
import sys
from pathlib import Path

IGNORE_SUFFIXES = (".1", ".old", ".gz", ".tmp", ".bz2", ".xz")


def should_consider(path: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    return not path.name.endswith(IGNORE_SUFFIXES)


def collect_targets(dirs: list[str], files: list[str]) -> list[Path]:
    seen: set[Path] = set()
    out: list[Path] = []
    for d in dirs:
        dp = Path(d).expanduser()
        if not dp.is_dir():
            continue
        for p in sorted(dp.iterdir()):
            rp = p.resolve()
            if rp not in seen and should_consider(p):
                seen.add(rp)
                out.append(p)
    for f in files:
        fp = Path(f).expanduser()
        rp = fp.resolve()
        if rp not in seen and should_consider(fp):
            seen.add(rp)
            out.append(fp)
    return out


def rotate_file(path: Path, max_bytes: int, keep_bytes: int, dry_run: bool = False) -> tuple[str, int, int]:
    """返回 (status, before_bytes, after_bytes)。status: rotated / skipped-small / skipped-missing。"""
    try:
        st = path.lstat()
    except OSError:
        return "skipped-missing", 0, 0
    size = st.st_size
    if size <= max_bytes:
        return "skipped-small", size, size
    if dry_run:
        return "would-rotate", size, min(size, keep_bytes)

    with path.open("rb") as rf:
        rf.seek(max(0, size - keep_bytes))
        tail = rf.read()

    # 先原子落 .1 尾部快照，再原地重写主文件（保 inode）
    tmp_snapshot = path.with_name(path.name + ".tmp")
    with tmp_snapshot.open("wb") as tf:
        tf.write(tail)
    os.replace(tmp_snapshot, path.with_name(path.name + ".1"))

    with path.open("r+b") as mf:
        mf.seek(0)
        mf.write(tail)
        mf.truncate()
    return "rotated", size, len(tail)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dir", action="append", default=[], help="扫描该目录下一层普通日志文件（可多次指定）")
    ap.add_argument("--file", action="append", default=[], help="显式指定单个日志文件（可多次指定）")
    ap.add_argument("--max-mb", type=float, default=20.0, help="超过该 MB 数才轮转（默认 20）")
    ap.add_argument("--keep-mb", type=float, default=5.0, help="原地保留尾部 MB 数（默认 5）")
    ap.add_argument("--dry-run", action="store_true", help="只打印计划，不写入任何文件")
    args = ap.parse_args(argv)

    if args.max_mb <= 0 or args.keep_mb < 0 or args.keep_mb > args.max_mb:
        print("参数错误：需满足 0 <= keep-mb <= max-mb 且 max-mb > 0", file=sys.stderr)
        return 2

    max_bytes = int(args.max_mb * 1024 * 1024)
    keep_bytes = int(args.keep_mb * 1024 * 1024)
    targets = collect_targets(args.dir, args.file)

    lock_path = Path(os.environ.get("TMPDIR", "/tmp")) / f"fleet-log-rotate-{os.getuid()}.lock"
    with lock_path.open("w") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        rc = 0
        for t in targets:
            try:
                status, before, after = rotate_file(t, max_bytes, keep_bytes, args.dry_run)
                if status in ("rotated", "would-rotate"):
                    print(f"{status} {t}: {before} -> {after} bytes")
            except OSError as exc:
                rc = 1
                print(f"ERROR {t}: {exc}", file=sys.stderr)
    return rc


if __name__ == "__main__":
    sys.exit(main())
