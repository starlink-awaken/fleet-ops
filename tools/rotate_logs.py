#!/opt/homebrew/bin/python3.13
# /// script
# requires-python = ">=3.11"
# ///
"""按 config/logs.toml 轮转本机日志(copytruncate + gzip)。每天由 launchd 调用一次。

  rotate_logs.py            执行
  rotate_logs.py --dry-run  只列出会轮转/清理哪些文件

两种条目(config/logs.toml):
  paths            超过 max_mb 就 copytruncate + gzip,保留 keep 份(自己持有文件的 launchd 日志)
  prune_after_days 删除超过 N 天未修改的文件(应用自己按会话/按天新建日志的目录,如 DoubaoWork、Codex)
                   只删普通文件,不跟随符号链接,只处理 $HOME 之下,支持 ** 递归
"""
from __future__ import annotations

import argparse
import fcntl
import glob
import gzip
import os
import shutil
import sys
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path

import events
from alert_lock import ALERT_EVENTS_FILENAME, state_lock
from alert_store import recover_locked, sync_directory
import heartbeat
from fleetlib import CONFIG, load_toml, local_host_id


def rotate(path: Path, max_bytes: int, keep: int) -> bool:
    """超过阈值则轮转,返回是否轮转了。.1.gz 最新,.keep.gz 最旧(被丢弃)。"""
    alert_log = path.name == ALERT_EVENTS_FILENAME and path.parent.is_dir()
    with state_lock(path.parent) if alert_log else nullcontext():
        if alert_log:
            recover_locked(path.parent)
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
        # 临时文件名带 PID 唯一化（2026-12-30）：原固定 `.1.gz.tmp` 在两个实例并发时互相 replace 导致 FileNotFoundError。
        tmp = path.with_name(f"{path.name}.{os.getpid()}.1.gz.tmp")
        try:
            # 固定 mtime=0 + 不写文件名 ⇒ 压缩输出字节级确定（不随运行时刻漂移）。
            # 两层 with 显式 flush/close 后再原子 replace。
            with open(path, "rb") as fin, open(tmp, "wb") as fraw:
                with gzip.GzipFile(filename="", mode="wb", fileobj=fraw, mtime=0,
                                    compresslevel=6) as fout:
                    shutil.copyfileobj(fin, fout)
            if alert_log:
                with open(tmp, "rb") as archive:
                    os.fsync(archive.fileno())
            tmp.replace(path.with_name(f"{path.name}.1.gz"))
        finally:
            tmp.unlink(missing_ok=True)
        if alert_log:
            sync_directory(path.parent)
        with open(path, "r+b") as fh:  # copytruncate:持有者继续写同一个文件
            fh.truncate(0)
            if alert_log:
                os.fsync(fh.fileno())
        return True


def prune_targets(entries: list[dict], me: str | None, *, now: float | None = None,
                  home: Path | None = None) -> list[tuple[Path, int]]:
    """返回 (文件, 大小) 列表:本机条目里 prune_after_days 到期的普通文件。"""
    now = time.time() if now is None else now
    home = (home or Path.home()).resolve()
    out: list[tuple[Path, int]] = []
    for e in entries:
        if e.get("host") != me or "prune_after_days" not in e:
            continue
        limit = float(e["prune_after_days"]) * 86400
        for pattern in e["paths"]:
            for f in glob.glob(os.path.expanduser(pattern), recursive=True):
                path = Path(f)
                try:
                    if path.is_symlink() or not path.is_file():
                        continue
                    if home not in path.resolve().parents:  # 只动 $HOME 之下
                        continue
                    st = path.stat()
                except OSError:
                    continue
                if now - st.st_mtime > limit:
                    out.append((path, st.st_size))
    return out


def target_specs(entries: list[dict], me: str | None, defaults: dict | None = None) -> list[tuple[Path, int, int]]:
    defaults = defaults or {}
    out: list[tuple[Path, int, int]] = []
    for e in entries:
        if e.get("host") != me or "prune_after_days" in e:
            continue
        max_bytes = int(float(e.get("max_mb", defaults.get("max_mb", 5))) * 1024 * 1024)
        keep = int(e.get("keep", defaults.get("keep", 3)))
        if keep < 1:
            raise ValueError(f"invalid keep for {e.get('host')}: {keep}")
        for pattern in e["paths"]:
            for f in sorted(glob.glob(os.path.expanduser(pattern))):
                if not f.endswith(".gz") and ".gz." not in f and os.path.isfile(f):
                    out.append((Path(f), max_bytes, keep))
    return out


def targets(entries: list[dict], me: str | None) -> list[Path]:
    return [path for path, _, _ in target_specs(entries, me)]


@contextmanager
def _rotation_lock(lock_path: Path):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "w") as lf:
        try:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if a.dry_run:
        return _run(a)
    lock_path = Path(os.environ.get(
        "FLEET_ROTATE_LOCK",
        str(Path.home() / ".local/state/fleet-ops/logrotate.lock"),
    ))
    with _rotation_lock(lock_path) as acquired:
        if not acquired:
            print("另一 logrotate 实例正在运行，本轮安全跳过")
            return 0
        return _run(a)


def _run(a: argparse.Namespace) -> int:
    cfg = load_toml(CONFIG / "logs.toml")
    d = cfg.get("defaults", {})
    max_bytes, keep = int(d.get("max_mb", 5) * 1024 * 1024), int(d.get("keep", 3))
    me = local_host_id()
    if me is None:
        print("本机身份未知", file=sys.stderr)
        return 2
    t0 = time.time()
    rotated = pruned = freed = 0
    for f, entry_max_bytes, entry_keep in target_specs(cfg["log"], me, d):
        size = f.stat().st_size
        if size <= entry_max_bytes:
            continue
        print(f"{'将轮转' if a.dry_run else '轮转'} {f} ({size / 1024 / 1024:.1f}MB)")
        if not a.dry_run and rotate(f, entry_max_bytes, entry_keep):
            rotated += 1
    for f, size in prune_targets(cfg["log"], me):
        print(f"{'将清理' if a.dry_run else '清理'} {f} ({size / 1024 / 1024:.1f}MB)")
        freed += size
        if not a.dry_run:
            try:
                f.unlink()
                pruned += 1
            except OSError as ex:
                print(f"  清理失败: {ex}", file=sys.stderr)
    summary = f"轮转 {rotated} 个、清理 {pruned} 个(释放 {freed / 1024 / 1024:.0f}MB)"
    if not a.dry_run:
        heartbeat.beat("logrotate")
        events.emit("logrotate", "ok", duration=time.time() - t0, detail=summary)
    print(f"完成: {summary}" if not a.dry_run else f"演练: 将释放约 {freed / 1024 / 1024:.0f}MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
