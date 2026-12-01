"""Local POSIX locks shared by the alert writer and event log rotation."""

import fcntl
import hashlib
import os
import stat
from contextlib import contextmanager
from pathlib import Path

ALERT_EVENTS_FILENAME = "events.jsonl"


@contextmanager
def _lock(path: Path):
    # Keep the file in place so all processes lock the same inode.
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        opened = os.fstat(fd)
        if (not stat.S_ISREG(opened.st_mode) or opened.st_uid != os.geteuid()
                or opened.st_nlink != 1 or opened.st_mode & 0o077):
            raise OSError(f"Unsafe alert lock file: {path}")
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def state_lock(directory: Path):
    """Serialize state changes and event append/rotation in this directory."""
    return _lock(directory / ".alerts.lock")


def key_lock(directory: Path, key: str):
    """Serialize one alert across delivery and actions using 128 shared slots."""
    slot = hashlib.sha256(key.encode()).digest()[0] % 128
    return _lock(directory / f".alert-key-{slot:02x}.lock")
