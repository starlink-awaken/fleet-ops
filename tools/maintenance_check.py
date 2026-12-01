#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""逐台核对运维验收回执，另行显示既有采集快照中的可达性。"""
from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from fleetlib import REPO, STATUSES, load_inventory, state_dir, valid_node_types

sys.path.insert(0, str(REPO))
from hawkui.observation import STALE_AFTER_S, host_observed_at, valid_epoch

CHECKS = ("identity", "management_access", "network_performance", "service_health",
          "monitoring", "updates", "backup_restore")
RECEIPT_STATES = ("PASS", "PENDING", "BLOCKED")
STATES = (*RECEIPT_STATES, "INVALID")
IDENTIFIER = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                       r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])")
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
SAMPLE_STATES = {"up": "UP", "down": "DOWN", "noaccess": "NO_ACCESS", "skipped": "SKIPPED"}


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def read_json(path: Path, max_bytes: int):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
            raise ValueError("invalid JSON file type or size")
        raw = stream.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError("oversized JSON file")
    value = json.loads(raw, object_pairs_hook=unique_object)
    if not isinstance(value, dict):
        raise ValueError("expected JSON object")
    return value


def valid_identifier(value):
    return isinstance(value, str) and IDENTIFIER.fullmatch(value) is not None


def valid_reference(value):
    # 只核引用形状。引用内容不打开、不回显。
    return (isinstance(value, str) and 0 < len(value) <= 240 and value.isprintable()
            and not any(c.isspace() or c in "?=\\" for c in value))


def valid_verification_time(value, now):
    if not isinstance(value, str) or TIMESTAMP.fullmatch(value) is None:
        return False
    try:
        return EPOCH < datetime.fromisoformat(value) <= now
    except ValueError:
        return False


def check_receipt_item(item, now):
    if not isinstance(item, dict) or set(item) - {"status", "verified_at", "evidence"}:
        return {"status": "INVALID"}
    status = item.get("status")
    if status == "PENDING" and set(item) == {"status"}:
        return {"status": "PENDING"}
    if (status not in RECEIPT_STATES or not valid_reference(item.get("evidence"))
            or not valid_verification_time(item.get("verified_at"), now)):
        return {"status": "INVALID"}
    return {"status": status, "verified_at": item["verified_at"], "evidence_present": True}


def read_receipt(directory, hid, now):
    try:
        if directory.is_symlink():
            raise ValueError("symlink maintenance directory")
        receipt = read_json(directory / f"{hid}.json", 65536)
        if (set(receipt) != {"schema", "host_id", "checks"} or type(receipt["schema"]) is not int
                or receipt["schema"] != 1 or receipt["host_id"] != hid
                or not isinstance(receipt["checks"], dict) or set(receipt["checks"]) - set(CHECKS)):
            raise ValueError("invalid maintenance receipt")
    except FileNotFoundError:
        return "MISSING", {key: {"status": "PENDING"} for key in CHECKS}
    except (OSError, ValueError, RecursionError):
        return "INVALID", {key: {"status": "INVALID"} for key in CHECKS}

    checks = {
        key: check_receipt_item(receipt["checks"].get(key, {"status": "PENDING"}), now)
        for key in CHECKS
    }
    return ("INVALID" if any(item["status"] == "INVALID" for item in checks.values()) else "OK"), checks


def read_snapshot(path, now):
    try:
        snapshot = read_json(path, 16 * 1024 * 1024)
        if (not isinstance(snapshot.get("hosts"), dict) or not valid_epoch(snapshot.get("ts"), now)
                or snapshot.get("collection_scope") not in (None, "full", "partial")
                or (snapshot.get("collection_scope") == "partial"
                    and not isinstance(snapshot.get("selected_host_ids"), list))):
            raise ValueError("invalid collection snapshot")
    except FileNotFoundError:
        return "MISSING", {}
    except (OSError, ValueError, RecursionError):
        return "INVALID", {}
    return ("STALE" if now - snapshot["ts"] > STALE_AFTER_S else "FRESH"), snapshot


def declared_entry(host, ids):
    if host.get("status") not in ("active", "optional"):
        return False
    fields = {"tailnet": ("tailnet_ip", "tailnet_name"), "lan": ("lan_ip",),
              "alias": ("ssh_alias",), "via": ("lan_ip",)}
    reach = host.get("reach")
    if not isinstance(reach, str) or reach not in fields:
        return False
    if reach == "via":
        via = host.get("via")
        if not valid_identifier(via) or via == host["id"] or ids[via] != 1:
            return False
    return any(isinstance(host.get(key), str) and host[key].strip() for key in fields[reach])


def reachability(host, ids, snapshot, now):
    entry_status = "DECLARED" if declared_entry(host, ids) else "NO_ENTRY"
    hid = host.get("id")
    samples = snapshot.get("hosts", {})
    result = {"entry_status": entry_status, "sample_status": "UNKNOWN", "age_s": None}
    if not snapshot or not valid_identifier(hid):
        return result
    if hid not in samples:
        return {**result, "sample_status": "UNSAMPLED"}
    record = samples[hid]
    if not isinstance(record, dict):
        return result
    observed = host_observed_at(hid, record, snapshot, now)
    if observed is None:
        return result
    state = record.get("state")
    age = now - observed
    sampled = SAMPLE_STATES.get(state, "UNKNOWN") if isinstance(state, str) else "UNKNOWN"
    return {**result, "sample_status": "STALE" if age > STALE_AFTER_S else sampled,
            "age_s": round(age, 1)}


def build_report(hosts, directory, now):
    entries = hosts if isinstance(hosts, list) else []
    valid_inventory = bool(entries)
    rows = []
    snapshot_status, snapshot = read_snapshot(directory / "state.json", now)
    counts = Counter({status: 0 for status in STATES})
    ids = Counter(host["id"] for host in entries
                  if isinstance(host, dict) and valid_identifier(host.get("id")))
    verification_cutoff = datetime.fromtimestamp(now, timezone.utc)
    for index, entry in enumerate(entries):
        host = entry if isinstance(entry, dict) else {}
        hid, role, status = host.get("id"), host.get("role"), host.get("status")
        node_types = host.get("node_types", [])
        labels_valid = valid_node_types(node_types)
        error = None
        if not valid_identifier(hid):
            error = "INVALID_ID"
        elif ids[hid] != 1:
            error = "DUPLICATE_ID"
        elif not valid_identifier(role):
            error = "INVALID_ROLE"
        elif status not in STATUSES:
            error = "INVALID_INVENTORY_STATUS"
        elif not labels_valid:
            error = "INVALID_NODE_TYPES"

        if error:
            valid_inventory = False
            receipt_status = "UNREAD"
            checks = {key: {"status": "PENDING"} for key in CHECKS}
            reach = {"entry_status": "UNKNOWN", "sample_status": "UNKNOWN", "age_s": None}
            verdict = "INVALID"
        else:
            receipt_status, checks = read_receipt(directory / "maintenance", hid, verification_cutoff)
            reach = reachability(host, ids, snapshot, now)
            outcomes = {item["status"] for item in checks.values()}
            verdict = next((item for item in ("INVALID", "BLOCKED", "PENDING") if item in outcomes), "PASS")

        counts[verdict] += 1
        rows.append({"id": hid if valid_identifier(hid) else f"<inventory:{index + 1}>",
                     "role": role if valid_identifier(role) else None,
                     "node_types": node_types if labels_valid else None,
                     "inventory_status": status if status in STATUSES else None,
                     "status": verdict, "receipt_status": receipt_status, "error": error,
                     "checks": checks, "reachability": reach})

    return {"schema": 1, "inventory_status": "OK" if valid_inventory else "INVALID",
            "snapshot_status": snapshot_status, "summary": dict(counts), "hosts": rows}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    formats = parser.add_mutually_exclusive_group()
    formats.add_argument("--summary", action="store_true", help="仅输出一行舰队汇总")
    formats.add_argument("--json", action="store_true", help="输出机读逐台结果")
    args = parser.parse_args(argv)
    try:
        hosts = load_inventory()
    except (OSError, KeyError, ValueError):
        hosts = None
    report = build_report(hosts, state_dir(), time.time())
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        counts = " ".join(f"{key}={value}" for key, value in report["summary"].items())
        print(f"maintenance {counts} inventory={report['inventory_status']} snapshot={report['snapshot_status']}")
        if not args.summary:
            for row in report["hosts"]:
                reach = row["reachability"]
                checks = " ".join(f"{key}={item['status']}" for key, item in row["checks"].items())
                age = f" age={reach['age_s']}s" if reach["age_s"] is not None else ""
                error = f" error={row['error']}" if row["error"] else ""
                print(f"{row['id']} {row['role'] or '?'} {row['inventory_status'] or '?'} {row['status']} "
                      f"receipt={row['receipt_status']} entry={reach['entry_status']} "
                      f"sample={reach['sample_status']}{age}{error} {checks}")
    if report["inventory_status"] == "INVALID" or report["summary"]["INVALID"] or report["snapshot_status"] == "INVALID":
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
