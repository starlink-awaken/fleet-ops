"""Aggregate restricted Tailnet discovery signals without publishing identities."""

from collections import Counter, defaultdict
from datetime import datetime, timezone
from ipaddress import ip_address, ip_network
import re


SOURCE = "infra-ops-01"
SCOPE = "tailnet_device_discovery"
PACKET_FIELDS = {
    "schema_version", "source", "status", "last_success_at", "fresh_until", "checked_at", "signals",
}
RECEIPT_FIELDS = {"status", "checked_at", "received_total", "latest_received_at"}
SIGNAL_FIELDS = {"name", "addresses", "presence", "authorized", "external"}
COUNT_FIELDS = (
    "present", "offline_absent", "inventory_clue", "identity_conflict",
    "server_candidate", "mobile_endpoint", "external", "needs_tailnet_approval",
)
DEVICE_RANGES = (ip_network("100.64.0.0/10"), ip_network("fd7a:115c:a1e0::/48"))
DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
UTC_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:\+00:00|Z)"
)


def _timestamp(value):
    if not isinstance(value, str) or not UTC_TIMESTAMP.fullmatch(value):
        raise ValueError("invalid UTC timestamp")
    return datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)


def _check_device_name(name):
    if not isinstance(name, str) or not (1 <= len(name) <= 253):
        raise ValueError("invalid device name")
    if not all(DNS_LABEL.fullmatch(label) for label in name.split(".")):
        raise ValueError("invalid device name")


def _check_address(address):
    if not isinstance(address, str) or len(address) > 39 or "%" in address:
        raise ValueError("invalid Tailnet address")
    parsed = ip_address(address)
    if str(parsed) != address or not any(parsed in network for network in DEVICE_RANGES):
        raise ValueError("invalid Tailnet address")


def _check_packet(packet, now):
    if (
        not isinstance(packet, dict) or set(packet) not in (
            PACKET_FIELDS, PACKET_FIELDS | {"enrollment_receipts"},
        )
        or type(packet["schema_version"]) is not int or packet["schema_version"] != 1
        or packet["source"] != SOURCE or packet["status"] not in ("ok", "error")
    ):
        raise ValueError("invalid device packet")
    checked = _timestamp(packet["checked_at"])
    if checked > now:
        raise ValueError("future device observation")
    signals = packet["signals"]
    if not isinstance(signals, list) or len(signals) > 4096:
        raise ValueError("invalid device signals")
    if packet["last_success_at"] is None:
        if packet["fresh_until"] is not None or signals or packet["status"] != "error":
            raise ValueError("missing successful observation")
        return None
    success = _timestamp(packet["last_success_at"])
    fresh_until = _timestamp(packet["fresh_until"])
    if success > checked or success >= fresh_until or (packet["status"] == "ok" and success != checked):
        raise ValueError("invalid device observation chronology")
    for signal in signals:
        if (
            not isinstance(signal, dict) or set(signal) != SIGNAL_FIELDS
            or signal["presence"] not in ("present", "not_present")
            or not isinstance(signal["authorized"], bool)
            or (signal["external"] is not None and not isinstance(signal["external"], bool))
        ):
            raise ValueError("invalid device signal")
        if signal["name"] is not None:
            _check_device_name(signal["name"])
        addresses = signal["addresses"]
        if not isinstance(addresses, list) or len(addresses) > 16:
            raise ValueError("invalid device addresses")
        for address in addresses:
            _check_address(address)
        if len(addresses) != len(set(addresses)):
            raise ValueError("duplicate device address")
    return fresh_until


def _inventory_index(hosts):
    names, addresses = defaultdict(set), defaultdict(set)
    ids = set()
    for host in hosts:
        if not isinstance(host, dict) or not isinstance(host.get("id"), str) or not host["id"]:
            raise ValueError("invalid fleet identity")
        identity = host["id"]
        if identity in ids:
            raise ValueError("duplicate fleet identity")
        ids.add(identity)
        name, address = host.get("tailnet_name"), host.get("tailnet_ip")
        if name not in (None, ""):
            if not isinstance(name, str):
                raise ValueError("invalid fleet name")
            name = name.removesuffix(".").lower()
            _check_device_name(name)
            names[name].add(identity)
        if address not in (None, ""):
            _check_address(address)
            addresses[address].add(identity)
    return names, addresses


def _device_counts(signals, hosts, mobile_endpoint_name):
    fleet_names, fleet_addresses = _inventory_index(hosts)
    signal_names = Counter(row["name"].split(".", 1)[0] for row in signals if row["name"])
    signal_addresses = Counter(address for row in signals for address in row["addresses"])
    counts = dict.fromkeys(COUNT_FIELDS, 0)
    for row in signals:
        if row["presence"] == "not_present":
            counts["offline_absent"] += 1
            continue
        counts["present"] += 1
        name, addresses = row["name"], row["addresses"]
        short_name = name.split(".", 1)[0] if name else None
        mobile = bool(short_name and mobile_endpoint_name.fullmatch(short_name))
        counts["mobile_endpoint"] += mobile
        counts["external"] += row["external"] is True
        counts["needs_tailnet_approval"] += not row["authorized"]

        names = fleet_names.get(name, set()) | fleet_names.get(short_name, set())
        matches = set().union(*(fleet_addresses.get(address, set()) for address in addresses))
        evidence = names or matches
        collision = signal_names[short_name] > 1 or any(signal_addresses[ip] > 1 for ip in addresses)
        if collision or (evidence and (len(names) != 1 or names != matches or row["external"] is True)):
            counts["identity_conflict"] += 1
        elif evidence:
            counts["inventory_clue"] += 1
        elif name and addresses and row["authorized"] and row["external"] is False and not mobile:
            counts["server_candidate"] += 1
    return counts


def _receipt_summary(data, now):
    invalid = dict.fromkeys(RECEIPT_FIELDS)
    invalid["status"] = "invalid"
    try:
        if not isinstance(data, dict) or set(data) != RECEIPT_FIELDS:
            return invalid
        checked = _timestamp(data["checked_at"])
        if checked > now:
            return invalid
        total, latest = data["received_total"], data["latest_received_at"]
        if data["status"] == "unavailable":
            return data if total is None and latest is None else invalid
        if (data["status"] != "ok" or type(total) is not int or not 0 <= total <= 2147483647
                or (total == 0) != (latest is None)
                or (latest is not None and _timestamp(latest) > checked)):
            return invalid
    except ValueError:
        return invalid
    return data


def summarize_discovery(packet, hosts, mobile_endpoint_name, *, now=None):
    """Return only counters and the timestamps needed to judge their freshness.

    The inventory clue and candidate counters never imply identity or admission.
    The offline_absent counter means absent from the device list, not unreachable.
    """
    report = {
        "schema_version": 1, "source": SOURCE, "scope": SCOPE, "status": "unavailable",
        "checked_at": None, "last_success_at": None, "fresh_until": None, "counts": None,
    }
    if packet is None:
        return report
    now = datetime.now(timezone.utc) if now is None else now
    try:
        fresh_until = _check_packet(packet, now)
        counts = _device_counts(packet["signals"], hosts, mobile_endpoint_name) if fresh_until else None
    except (TypeError, ValueError):
        return {**report, "status": "invalid"}
    status = packet["status"]
    if status == "ok" and fresh_until <= now:
        status = "stale"
    if "enrollment_receipts" in packet:
        report["enrollment_receipts"] = _receipt_summary(packet["enrollment_receipts"], now)
    return {
        **report, "status": status, "counts": counts, "checked_at": packet["checked_at"],
        "last_success_at": packet["last_success_at"], "fresh_until": packet["fresh_until"],
    }
