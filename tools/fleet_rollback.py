"""Local configuration snapshots and fail-closed rollback for fleet-change-log.sh."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = 2


def require_real(path: Path) -> None:
    """Reject symlink ancestor traversal and non-absolute paths."""
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError(f"路径不安全: {path}")


def digest(path: Path) -> str:
    """Identity of the exact tree, including empty directories and all file types/modes."""
    require_real(path)
    rows = []

    def walk(item: Path, relative: str) -> None:
        info = item.lstat()
        mode = stat.S_IMODE(info.st_mode)
        metadata = [relative, mode, info.st_uid, info.st_gid]
        if stat.S_ISDIR(info.st_mode):
            rows.append(["directory", *metadata])
            for child in sorted(item.iterdir()):
                walk(child, f"{relative}/{child.name}")
        elif stat.S_ISREG(info.st_mode):
            with item.open("rb") as source:
                h = hashlib.sha256()
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    h.update(chunk)
            rows.append(["file", *metadata, h.hexdigest()])
        else:
            raise ValueError(f"不支持符号链接或特殊文件: {item}")

    walk(path, ".")
    return hashlib.sha256(json.dumps(rows, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


def fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def fsync_tree(path: Path) -> None:
    if path.is_dir():
        for child in path.iterdir():
            fsync_tree(child)
        fsync_dir(path)
    else:
        with path.open("rb") as stream:
            os.fsync(stream.fileno())


def pending_path(target: Path) -> Path:
    return target.parent / f".{target.name}.rollback.pending.json"


def reject_pending(target: Path) -> None:
    marker = pending_path(target)
    if marker.exists() or marker.is_symlink():
        raise ValueError(f"存在未完成回滚记录: {marker}；禁止重入，请人工核对台账/目标/暂存与 previous")


def publish_journal(marker: Path, record: dict) -> None:
    # The marker is durable before the first destructive rename. It is never
    # silently consumed/replayed by a new transaction.
    fd, temporary = tempfile.mkstemp(prefix=marker.name + ".", dir=marker.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(record, stream, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, marker)
        fsync_dir(marker.parent)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def clear_journal(marker: Path) -> None:
    marker.unlink()
    fsync_dir(marker.parent)


def copy_tree(source: Path, dest: Path) -> None:
    if source.is_dir():
        shutil.copytree(source, dest, symlinks=True)
    else:
        shutil.copy2(source, dest, follow_symlinks=False)


def append_record(ledger: Path, record: dict) -> None:
    # A single append, not rewrite, preserves unrelated ledger writers.
    payload = (json.dumps(record, ensure_ascii=False) + "\n").encode()
    with ledger.open("ab", buffering=0) as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        previous_size = stream.seek(0, os.SEEK_END)
        try:
            if stream.write(payload) != len(payload):
                raise OSError("台账写入不完整")
            os.fsync(stream.fileno())
            fsync_dir(ledger.parent)
        except OSError:
            # All in-repo appenders take the same lock. Remove a partial record
            # before returning failure, so a restored original cannot look committed.
            stream.truncate(previous_size)
            os.fsync(stream.fileno())
            raise


def new_record(component: str, action: str, path: Path, detail: Path, fp: str, **extra) -> dict:
    now = datetime.now(timezone.utc)
    return {
        "id": f"CHG-{now:%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:12]}",
        "ts": now.isoformat().replace("+00:00", "Z"),
        "component": component,
        "action": action,
        "reason": "手动快照" if action == "snapshot" else "回滚到 " + extra["snapshot_id"],
        "detail": str(detail),
        "path": str(path),
        "fingerprint": fp,
        "actor": os.environ.get("USER", "?"),
        "host": os.uname().nodename,
        **extra,
    }


def select_record(ledger: Path, change_id: str) -> dict:
    require_real(ledger)
    rows = []
    for line in ledger.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if row.get("id") == change_id:
            rows.append(row)
    if len(rows) != 1:
        raise ValueError("快照台账 ID 缺失或重复")
    row = rows[0]
    if row.get("action") != "snapshot" or row.get("snapshot_schema") != SCHEMA:
        raise ValueError("只支持有完整指纹的新格式快照；历史快照请人工核验")
    return row


@contextmanager
def component_lock(snap_root: Path, component: str):
    if not re.fullmatch(r"[a-z][a-z0-9-]*", component):
        raise ValueError("无效组件名")
    directory = snap_root / component
    require_real(directory)
    directory.mkdir(parents=True, exist_ok=True)
    lock_path = directory / ".lock"
    require_real(lock_path)
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield directory


def snapshot(ledger: Path, root: Path, component: str, target: Path) -> dict:
    require_real(ledger)
    with component_lock(root, component) as directory:
        reject_pending(target)
        fp = digest(target)
        dest = Path(tempfile.mkdtemp(prefix=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-"), dir=directory))
        try:
            copied = dest / target.name
            copy_tree(target, copied)
            if digest(copied) != fp or digest(target) != fp:
                raise ValueError("快照复制后指纹不一致")
            fsync_tree(copied)
            fsync_dir(dest)
            fsync_dir(directory)
            record = new_record(component, "snapshot", target, dest, fp, snapshot_schema=SCHEMA)
            append_record(ledger, record)
            return record
        except BaseException:
            shutil.rmtree(dest)
            raise


def rollback(ledger: Path, root: Path, component: str, target: Path, change_id: str, verifier: Path) -> dict:
    require_real(target)
    reject_pending(target)
    if not target.exists():
        raise ValueError("当前配置不存在，无法建立回退点")
    require_real(verifier)
    if not verifier.is_file() or not os.access(verifier, os.X_OK):
        raise ValueError("备份验证器缺失或不可执行")
    with component_lock(root, component) as directory:
        reject_pending(target)
        row = select_record(ledger, change_id)
        if row.get("component") != component or row.get("path") != str(target):
            raise ValueError("快照组件或目标路径不匹配")
        dest = Path(row["detail"])
        require_real(dest)
        if dest.parent != directory or not dest.is_dir():
            raise ValueError("快照路径不属于此组件")
        source = dest / target.name
        if list(dest.iterdir()) != [source]:
            raise ValueError("快照内容与目标不匹配")
        expected = row["fingerprint"]
        if digest(source) != expected:
            raise ValueError("快照指纹不匹配")
        if subprocess.run([str(verifier)], check=False).returncode != 0:
            raise ValueError("备份可恢复性验证失败，拒绝回滚")

        # Stage on the same filesystem as the live configuration; do not overlay a directory.
        original_digest = digest(target)
        if source.is_dir() != target.is_dir():
            raise ValueError("快照与当前配置类型不匹配")
        work = Path(tempfile.mkdtemp(prefix=f".{target.name}.rollback-", dir=target.parent))
        staged, original = work / "staged", work / "previous"
        marker = pending_path(target)
        transaction_id = uuid.uuid4().hex
        preserve = False
        try:
            copy_tree(source, staged)
            if digest(staged) != expected or digest(target) != original_digest:
                raise ValueError("暂存指纹不一致或当前配置已变化")
            fsync_tree(staged)
            fsync_tree(target)
            fsync_dir(work)
            fsync_dir(target.parent)
            journal = {
                "transaction_id": transaction_id, "target": str(target),
                "component": component, "snapshot_id": change_id,
                "snapshot": str(source), "old_fingerprint": original_digest,
                "new_fingerprint": expected, "work_dir": str(work),
                "staged": str(staged), "previous": str(original),
            }
            # Retain all recovery material whenever a durable marker may exist.
            preserve = True
            try:
                publish_journal(marker, journal)
            except BaseException:
                preserve = marker.exists() or marker.is_symlink()
                if preserve:
                    print(f"事务标记可能已写入: {marker}；保留暂存材料", file=sys.stderr)
                raise
            os.replace(target, original)
            try:
                fsync_dir(work)
                fsync_dir(target.parent)
                os.replace(staged, target)
                fsync_dir(work)
                fsync_dir(target.parent)
                if digest(target) != expected or digest(original) != original_digest:
                    raise ValueError("回滚读回或原配置回退点指纹不一致")
                record = new_record(
                    component, "rollback", target, dest, expected,
                    snapshot_id=change_id, transaction_id=transaction_id,
                    previous_config=str(original), previous_fingerprint=original_digest,
                )
                append_record(ledger, record)
            except BaseException:
                try:
                    if target.exists():
                        os.replace(target, staged)
                    os.replace(original, target)
                    fsync_dir(work)
                    fsync_dir(target.parent)
                    if digest(target) != original_digest:
                        raise ValueError("原配置恢复后的指纹不一致")
                    clear_journal(marker)
                    preserve = False
                except BaseException:
                    print(f"回滚失败，保留恢复材料: {work}；检查 {marker}", file=sys.stderr)
                    raise
                raise
            # Commit has been recorded. Keep the verified prior config as a
            # durable safety copy; never roll back a committed ledger entry
            # because marker cleanup fails. A surviving marker blocks reentry.
            clear_journal(marker)
            return record
        finally:
            if not preserve:
                try:
                    shutil.rmtree(work)
                except OSError:
                    print(f"清理暂存目录失败，需人工检查: {work}", file=sys.stderr)


def main() -> int:
    try:
        action, ledger_arg, *args = sys.argv[1:]
        ledger = Path(ledger_arg)
        if action == "component":
            row = select_record(ledger, args[0])
            print(row["component"])
            return 0
        root, component, target = Path(args[0]), args[1], Path(args[2])
        if action == "snapshot":
            record = snapshot(ledger, root, component, target)
            print(f"快照已存: {record['detail']} ({record['id']})")
        elif action == "rollback":
            record = rollback(ledger, root, component, target, args[3], Path(args[4]))
            print(f"✅ 已从快照恢复并读回验证: {record['detail']} ({record['id']})")
        else:
            raise ValueError("未知操作")
        return 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
