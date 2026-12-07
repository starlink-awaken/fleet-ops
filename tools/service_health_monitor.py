#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""运行登记的 DNS/HTTPS 服务检查并将状态接入 Fleet Ops 告警生命周期。"""
from __future__ import annotations

import argparse
import json
import os
import stat
import sys
import tempfile
import time
from pathlib import Path

# `python -I path/to/script.py` omits the script directory from sys.path.
# Add only this checkout's tools directory before importing sibling modules.
_TOOLS_DIR = str(Path(__file__).resolve().parent)
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

from fleetlib import INVENTORY, load_toml, state_dir
import notify
import service_health

CHECK_TYPES = {"address", "tcp", "udp", "https", "tls_expiry"}


def _secure_parent(path: Path, *, create: bool) -> None:
    """Reject path redirection and writable ancestors before storing private state."""
    absolute = path.absolute()
    current = Path(absolute.anchor)
    for part in absolute.parts[1:-1]:
        current /= part
        try:
            info = current.lstat()
        except FileNotFoundError:
            if not create:
                raise
            current.mkdir(mode=0o700)
            info = current.lstat()
        if stat.S_ISLNK(info.st_mode):
            # macOS publishes /tmp and /var as root-owned aliases into /private.
            # Resolve only these immutable system aliases; arbitrary symlinked
            # parents remain rejected.
            if current.as_posix() not in ("/tmp", "/var") or info.st_uid != 0:
                raise PermissionError("service health state has an unsafe symlink parent")
            current = current.resolve(strict=True)
            info = current.lstat()
        shared_sticky = info.st_uid == 0 and bool(info.st_mode & stat.S_ISVTX)
        writable_by_others = info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.geteuid())
                or (writable_by_others and not shared_sticky)):
            raise PermissionError("service health state has an unsafe parent directory")
    try:
        parent = absolute.parent.lstat()
    except FileNotFoundError:
        if not create:
            raise
        absolute.parent.mkdir(mode=0o700)
        parent = absolute.parent.lstat()
    if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.geteuid()
            or parent.st_mode & 0o077):
        raise PermissionError("service health state directory must be private and owned by this user")


def _write_snapshot(path: Path, snapshot: dict) -> None:
    _secure_parent(path, create=True)
    try:
        existing = path.lstat()
    except FileNotFoundError:
        existing = None
    if existing is not None and (
        not stat.S_ISREG(existing.st_mode) or existing.st_uid != os.geteuid() or existing.st_mode & 0o077
    ):
        raise PermissionError("service health snapshot must be a private regular file owned by this user")
    fd, raw_path = tempfile.mkstemp(prefix=".service-health-", dir=path.parent)
    temp_path = Path(raw_path)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(snapshot, stream, separators=(",", ":"), sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, path)
        dir_fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        temp_path.unlink(missing_ok=True)


def _read_snapshot(path: Path) -> dict:
    _secure_parent(path, create=False)
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise PermissionError("service health snapshot must be a private regular file owned by this user")
    with path.open(encoding="utf-8") as stream:
        value = json.load(stream)
    if not isinstance(value, dict):
        raise ValueError("service health snapshot must be an object")
    return value


def _receipt_path(output: Path) -> Path:
    return output.with_name(output.name + ".reconcile.json")


def _save_receipt(path: Path, state: str, snapshot: dict, *, completed_at: float | None = None) -> None:
    receipt = {"schema": 1, "state": state, "snapshot": snapshot}
    if completed_at is not None:
        receipt["completed_at"] = completed_at
    _write_snapshot(path, receipt)


def _load_receipt(path: Path) -> dict | None:
    try:
        receipt = _read_snapshot(path)
    except FileNotFoundError:
        return None
    except ValueError:
        quarantined = path.with_name(f"{path.name}.invalid.{time.time_ns()}")
        os.replace(path, quarantined)
        return {"state": "invalid_quarantined", "quarantine": quarantined.name}
    snapshot = receipt.get("snapshot") if isinstance(receipt, dict) else None
    endpoints = snapshot.get("endpoints") if isinstance(snapshot, dict) else None
    valid_endpoints = isinstance(endpoints, dict)
    if valid_endpoints:
        valid_endpoints = all(
            isinstance(row, dict)
            and isinstance(row.get("checks", {}), dict)
            and all(isinstance(name, str) and isinstance(result, str)
                    for name, result in row.get("checks", {}).items())
            for row in endpoints.values()
        )
    if (not isinstance(receipt, dict) or receipt.get("schema") != 1
            or receipt.get("state") not in ("pending", "complete")
            or not isinstance(snapshot, dict) or not valid_endpoints):
        quarantined = path.with_name(f"{path.name}.invalid.{time.time_ns()}")
        os.replace(path, quarantined)
        return {"state": "invalid_quarantined", "quarantine": quarantined.name}
    return receipt


def _check_names(endpoint: dict) -> tuple[str, ...]:
    health = endpoint.get("health") or {}
    if health.get("type") == "dns":
        return ("address", "udp", "tcp")
    names = ["address", "https"]
    if "expiry_warn_days" in health:
        names.append("tls_expiry")
    return tuple(names)


def _message(endpoint_id: str, check: str, result: str) -> str:
    return f"service endpoint {endpoint_id} check {check}: {result}"


def reconcile(snapshot: dict, endpoints: list[dict], *, now: float | None = None,
              emit=None, resolve=None) -> dict:
    """Apply sampled results; absent checks remain unknown and never resolve alerts."""
    now = time.time() if now is None else now
    emit = notify.send if emit is None else emit
    resolve = notify.resolve if resolve is None else resolve
    endpoint_by_id = {item["id"]: item for item in endpoints if item.get("health")}
    result_by_id = snapshot.get("endpoints")
    if not isinstance(result_by_id, dict):
        raise ValueError("health snapshot has no endpoint results")

    opened = resolved = unknown = delivery_failures = 0
    for endpoint_id, endpoint in endpoint_by_id.items():
        host = endpoint["host"]
        endpoint_result = result_by_id.get(endpoint_id, {})
        if not isinstance(endpoint_result, dict):
            unknown += len(_check_names(endpoint))
            continue
        check_results = endpoint_result.get("checks", {})
        if endpoint.get("status", "active") == "retired":
            check_results = {name: "PASS" for name in _check_names(endpoint)}
        if not isinstance(check_results, dict):
            unknown += len(_check_names(endpoint))
            continue
        unknown += sum(name not in check_results for name in _check_names(endpoint))
        for check_type, result in check_results.items():
            if check_type not in CHECK_TYPES or not isinstance(result, str):
                continue
            check = f"svc:{endpoint_id}:{check_type}"
            if result == "PASS":
                resolved += bool(resolve(host, check, now=now))
            else:
                receipt = emit(host, check, "warn", _message(endpoint_id, check_type, result), now=now)
                if isinstance(receipt, dict) and receipt.get("delivery_status") == "failed":
                    delivery_failures += 1
                opened += 1
    return {"opened_or_refreshed": opened, "resolved": resolved, "unknown": unknown,
            "delivery_failures": delivery_failures}


def run(inventory_path: Path, trust_dir: Path, output: Path) -> dict:
    inventory = load_toml(inventory_path)
    hosts = inventory["host"]
    endpoints = inventory.get("endpoint", [])
    errors = service_health.validate_endpoints(hosts, endpoints)
    if errors:
        raise ValueError("\n".join(errors))
    lifecycle = service_health.endpoint_lifecycle(endpoints)
    receipt_path = _receipt_path(output)
    receipt = _load_receipt(receipt_path)
    quarantined_receipt = (receipt.get("quarantine")
                           if receipt and receipt.get("state") == "invalid_quarantined" else None)
    if quarantined_receipt:
        receipt = None
    previous_incidents = {"delivery_failures": 0, "opened_or_refreshed": 0,
                          "resolved": 0, "unknown": 0}
    if receipt and receipt["state"] == "pending":
        previous = receipt["snapshot"]
        previous_incidents = reconcile(previous, endpoints)
        # The alert store durably records failed delivery and retries it on a later
        # observed cycle. Do not hold the health sampler hostage to that channel.
        _save_receipt(receipt_path, "complete", previous, completed_at=time.time())

    snapshot = service_health.observe(hosts, endpoints, trust_dir)
    snapshot["lifecycle"] = lifecycle
    _save_receipt(receipt_path, "pending", snapshot)
    _write_snapshot(output, snapshot)
    incidents = reconcile(snapshot, endpoints)
    statuses = {key: row.get("status") for key, row in snapshot["endpoints"].items()}
    _save_receipt(receipt_path, "complete", snapshot, completed_at=time.time())
    return {"observer": snapshot.get("observer"), "endpoint_status": statuses,
            "pending_reconciliation": False,
            "quarantined_receipt": quarantined_receipt,
            **{key: previous_incidents.get(key, 0) + incidents.get(key, 0)
               for key in ("delivery_failures", "opened_or_refreshed", "resolved", "unknown")}}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, default=INVENTORY)
    parser.add_argument("--trust-dir", type=Path, default=Path.home() / ".config/fleet-ops/service-trust")
    parser.add_argument("--output", type=Path, default=state_dir() / "service-health.json")
    args = parser.parse_args()
    try:
        report = run(args.inventory, args.trust_dir, args.output)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({"status": "UNREADABLE", "error": type(error).__name__}, separators=(",", ":")))
        return 1
    status = "ALERT_DELIVERY_FAILED" if report.get("delivery_failures") else "SAMPLED"
    print(json.dumps({"status": status, **report}, separators=(",", ":")))
    return 2 if status != "SAMPLED" else 0


if __name__ == "__main__":
    raise SystemExit(main())
