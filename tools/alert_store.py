"""Durable alert state and event append under the caller's state lock."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path

from alert_lock import ALERT_EVENTS_FILENAME

ALERTS_FILENAME = "alerts.json"
JOURNAL_FILENAME = ".alerts.pending.json"


@contextmanager
def _regular_file(path: Path, flags: int, *, private: bool = False):
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_nlink != 1 or (private and info.st_mode & 0o077)):
            raise OSError(f"Unsafe alert file: {path}")
        yield fd
    finally:
        os.close(fd)


def sync_directory(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _replace(path: Path, data: bytes, mode: int) -> None:
    # Use a distinct private staging file so a stale temp or symlink cannot be followed.
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".alert-write-", delete=False) as output:
        stage = Path(output.name)
        try:
            output.write(data)
            output.flush()
            os.fchmod(output.fileno(), mode)
            os.fsync(output.fileno())
            stage.replace(path)
            sync_directory(path.parent)
        finally:
            stage.unlink(missing_ok=True)


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _snapshot(path: Path) -> tuple[dict, str | None, int]:
    try:
        with _regular_file(path, os.O_RDONLY) as fd:
            with open(fd, "rb", closefd=False) as source:
                data = source.read()
                mode = stat.S_IMODE(os.fstat(fd).st_mode)
    except FileNotFoundError:
        return {}, None, 0o600
    alerts = json.loads(data)
    if not isinstance(alerts, dict):
        raise ValueError(f"Invalid alert state: {path}")
    return alerts, _digest(data), mode


def load_alerts(path: Path, *, for_write: bool = False) -> dict:
    try:
        return _snapshot(path)[0]
    except (OSError, ValueError):
        if for_write:
            raise
        return {}


def _state_bytes(alerts: dict) -> bytes:
    return json.dumps(alerts, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")


def _event_line(event: dict) -> bytes:
    return (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")


def _append_event(fd: int, suffix: bytes) -> None:
    remaining = memoryview(suffix)
    while remaining:
        length = os.write(fd, remaining)
        if not length:
            raise OSError("Alert event write made no progress")
        remaining = remaining[length:]
    os.fsync(fd)


def _event_suffix(fd: int, cursor: list[int], line: bytes) -> bytes:
    info = os.fstat(fd)
    device, inode, offset = cursor
    tail_size = info.st_size - offset
    if ((info.st_dev, info.st_ino) != (device, inode)
            or not 0 <= tail_size <= len(line)
            or (offset and os.pread(fd, 1, offset - 1) != b"\n")):
        raise OSError("Alert event log no longer matches the pending append position")
    tail = os.pread(fd, tail_size, offset)
    if len(tail) != tail_size or tail != line[:tail_size]:
        raise OSError("Unexpected bytes at the pending alert event position")
    return line[tail_size:]


def _read_journal(path: Path) -> dict:
    with _regular_file(path, os.O_RDONLY, private=True) as fd:
        with open(fd, encoding="utf-8", closefd=False) as source:
            record = json.load(source)
    if (not isinstance(record, dict)
            or set(record) != {"version", "key", "entry", "before", "after", "cursor", "event", "event_sha256"}
            or type(record["version"]) is not int or record["version"] != 1
            or not isinstance(record["key"], str) or not isinstance(record["entry"], dict)
            or not isinstance(record["event"], dict) or record["event"].get("key") != record["key"]
            or not isinstance(record["cursor"], list) or len(record["cursor"]) != 3
            or any(type(part) is not int or part < 0 for part in record["cursor"])):
        raise ValueError("Invalid pending alert journal")
    return record


def recover_locked(directory: Path) -> bool:
    """Finish a pending local write without calling any delivery channel."""
    journal = directory / JOURNAL_FILENAME
    try:
        record = _read_journal(journal)
    except FileNotFoundError:
        return False
    path = directory / ALERTS_FILENAME
    alerts, current, mode = _snapshot(path)
    if current != record["before"] and current != record["after"]:
        raise OSError("Alert state no longer matches the pending write")
    alerts[record["key"]] = record["entry"]
    data = _state_bytes(alerts)
    if _digest(data) != record["after"]:
        raise OSError("Pending alert state checksum mismatch")
    line = _event_line(record["event"])
    if _digest(line) != record["event_sha256"]:
        raise OSError("Pending alert event checksum mismatch")
    with _regular_file(directory / ALERT_EVENTS_FILENAME, os.O_RDWR | os.O_APPEND) as fd:
        suffix = _event_suffix(fd, record["cursor"], line)
        if current != record["after"]:
            _replace(path, data, mode)
        _append_event(fd, suffix)
    journal.unlink()
    sync_directory(directory)
    return True


def commit_locked(directory: Path, key: str, entry: dict, event: dict | None = None) -> None:
    """Commit one alert entry with its optional JSONL event, recoverable on restart."""
    recover_locked(directory)
    path = directory / ALERTS_FILENAME
    alerts, before, mode = _snapshot(path)
    alerts[key] = entry
    data = _state_bytes(alerts)
    if event is None:
        # Cooldown only changes the alert snapshot.
        _replace(path, data, mode)
        return
    with _regular_file(directory / ALERT_EVENTS_FILENAME, os.O_CREAT | os.O_RDWR | os.O_APPEND) as fd:
        info = os.fstat(fd)
        if info.st_size and os.pread(fd, 1, info.st_size - 1) != b"\n":
            raise OSError("Alert event log ends with an incomplete record")
        record = {"version": 1, "key": key, "entry": entry, "before": before, "after": _digest(data),
                  "cursor": [info.st_dev, info.st_ino, info.st_size], "event": event,
                  "event_sha256": _digest(_event_line(event))}
        _replace(directory / JOURNAL_FILENAME, json.dumps(record, ensure_ascii=False).encode("utf-8"), 0o600)
    recover_locked(directory)
