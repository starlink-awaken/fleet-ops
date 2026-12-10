"""Read the private operations summary and expose allowlisted observations."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import signal
import ssl
import stat
import tempfile
import time
from pathlib import Path

from aiohttp import ClientConnectionError, ClientError, ClientSession, ClientSSLError, ClientTimeout


SUMMARY_URL = "https://ops.remote.svc.unit.internal:9443/ops/summary"
REQUEST_TIMEOUT_SECONDS = 4
SSH_TIMEOUT_SECONDS = 2
MAX_RESPONSE_BYTES = 64 * 1024
STALE_AFTER_SECONDS = 660
SOURCE_STALE_AFTER_SECONDS = 900
MAX_CLOCK_SKEW_SECONDS = 30
SSH_ARGS = (
    "/usr/bin/ssh", "-nT", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
    "-o", "UpdateHostKeys=no", "-o", "ControlPath=none", "-o", "ConnectTimeout=2",
)
A_SSH_ADDRESS = "100.111.221.105"
A_SSH_TARGET = f"fleet-hawkui-ro@{A_SSH_ADDRESS}"
A_SUMMARY_COMMAND = "fleet-hawkui-read-v1"
A_HOST_KEY_SHA256 = "0ce9fd3205cf9bfb6029e72e5dfbff016f569c5583e04ee2b17c53826faa3d09"
A_READER_DIRECTORY = Path(".ssh/work-agent-hawkui-reader")
A_SSH_ARGS = (
    *SSH_ARGS, "-F", "/dev/null", "-p", "22",
    "-oControlMaster=no", "-oConnectionAttempts=1",
    "-oIdentityAgent=none", "-oIdentityFile=none", "-oCertificateFile=none",
    "-oIdentitiesOnly=yes", "-oPreferredAuthentications=publickey", "-oPubkeyAuthentication=yes",
    "-oPasswordAuthentication=no", "-oKbdInteractiveAuthentication=no",
    "-oGSSAPIAuthentication=no", "-oHostbasedAuthentication=no",
    "-oPubkeyAcceptedAlgorithms=ssh-ed25519", "-oHostKeyAlgorithms=ssh-ed25519",
    f"-oHostKeyAlias={A_SSH_ADDRESS}", "-oGlobalKnownHostsFile=/dev/null",
    "-oVerifyHostKeyDNS=no", "-oCheckHostIP=no",
    "-oProxyCommand=none", "-oProxyJump=none", "-oPermitLocalCommand=no",
    "-oClearAllForwardings=yes", "-oForwardAgent=no", "-oForwardX11=no",
)
M6_PROBES_COMMAND = '/bin/cat "$HOME/.local/state/work-agent-service-monitor/snapshot.json"'
ENDPOINT_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,79}")
CHECK_NAMES = {"tcp", "udp", "https", "address", "tls_expiry"}
CHECK_RESULTS = {
    "PASS", "DNS_ERROR", "NOT_AUTHORITATIVE", "UNEXPECTED_ANSWER", "QUERY_FAILED",
    "TIMEOUT", "PROBE_UNAVAILABLE", "TRUST_UNAVAILABLE", "CERTIFICATE_INVALID",
    "REQUEST_FAILED", "INVALID_RESPONSE", "UNEXPECTED_SOURCE", "STALE", "UNAVAILABLE",
}
TLS_EXPIRY_RESULTS = {
    "PASS", "CERTIFICATE_EXPIRING", "CERTIFICATE_INVALID", "TRUST_UNAVAILABLE",
    "TIMEOUT", "REQUEST_FAILED", "INVALID_RESPONSE",
}
INCIDENT_SOURCE_ERRORS = {"MISSING", "UNREADABLE", "MALFORMED", "STALE", "CLOCK_SKEW", "CAPACITY_LIMIT"}
INCIDENT_SOURCE_STATUSES = INCIDENT_SOURCE_ERRORS | {"FRESH", "DUPLICATE", "OUT_OF_ORDER"}
INCIDENT_LISTENER_CHECK = "listener_registration"
INCIDENT_LISTENER_NODES = ("infra-ops-01", "infra-net-01")
INCIDENT_RESPIRE_CHECK = "respire_readiness"
INCIDENT_RESPIRE_NODE = "compute-i9-01"
INCIDENT_SERVICE_LIMIT = 256
INCIDENT_CHECK_LIMIT = INCIDENT_SERVICE_LIMIT + len(INCIDENT_LISTENER_NODES) + 1
ROLE_STATES = ("FRESH", "STALE", "CLOCK_SKEW", "UNAVAILABLE")
ROLE_METRICS = ("cpu_used_pct", "mem_used_pct", "disk_used_pct")
ROLE_PATHS = ("lan", "tailnet")
ROLE_UNITS = ("nginx.service", "work-agent-dns-pilot.service", "tailscaled.service")
UNIT_STATES = ("active", "inactive", "failed", "transitioning", "unknown")
UNIT_SERVICE_HOSTS = ("exec-host-01", "vm-code-01", "vm-browser-01")
UNIT_ENDPOINT_SCHEMA = "unit-endpoint-health/v1"
UNIT_ENDPOINT_ALERT_SCHEMA = "unit-endpoint-alerts/v1"
UNIT_ENDPOINT_SOURCE = "unit-mac-03"
DERP_RELAY_SCHEMA = "fleet-derp-health/v1"
DERP_RELAY_REGIONS = {"900", "901"}
DERP_RELAY_RESULTS = ("PASS", "FAILED", "NOT_CONFIRMED")
DERP_RELAY_MAP_STATES = ("OK", "DRIFT", "UNAVAILABLE")
RESPIRE_BACKUP_SCHEMA = "fleet-respire-backup/v1"
RESPIRE_BACKUP_TIMING_FIELDS = {"schema", "source", "sampled_at"}
RESPIRE_BACKUP_FIELDS = RESPIRE_BACKUP_TIMING_FIELDS | {
    "archive_status", "archived_at", "recovery_status", "restored_at",
}
RESPIRE_ARCHIVE_PRESENT = ("VERIFIED", "OVERDUE")
RESPIRE_ARCHIVE_ABSENT = ("INVALID", "UNAVAILABLE")
RESPIRE_RECOVERY_VERIFIED = ("SAME_ARCHIVE", "OLDER_ARCHIVE")
UNIT_ENDPOINT_IDS = (
    "bot-01-lb-worker", "bot-02-lb-worker", "bot-03-lb-worker",
    "bot-04-lb-worker", "bot-05-pbs", "bot-06-lb-worker",
)
UNIT_ENDPOINT_REASONS = {
    "UP": {"VERIFIED"},
    "DOWN": {"TRANSPORT", "TLS", "HTTP_STATUS", "INVALID_RESPONSE", "IDENTITY"},
    "UNAVAILABLE": {"NOT_UNIT_LAN"},
}

SHADOW_ROUTES = {
    "infra-ops-01": ("local",),
    "infra-net-01": ("lan", "tailnet"),
    "exec-host-01": ("lan",),
    "vm-code-01": ("lan",),
    "vm-browser-01": ("lan",),
}
SHADOW_COUNT_FIELDS = (
    "site_paired_samples", "m6_paired_samples", "matched_pairs", "paired_cycles", "unpaired_cycles",
)
SHADOW_REASONS = {
    "central_host_unavailable",
    "central_invalid_file",
    "central_invalid_json",
    "central_missing",
    "central_time_mismatch",
    "central_unreadable",
    "clock_error",
    "clock_unverified",
    "cycle_mismatch",
    "incomplete_cycle",
    "invalid_a_envelope",
    "invalid_a_host",
    "invalid_a_identity",
    "invalid_b_envelope",
    "invalid_central_envelope",
    "invalid_central_source",
    "invalid_comparison",
    "invalid_exporter",
    "invalid_file",
    "invalid_json",
    "invalid_metrics",
    "invalid_pve_envelope",
    "invalid_pve_exporter",
    "invalid_route",
    "invalid_vm_envelope",
    "invalid_vm_exporter",
    "invalid_site",
    "invalid_site_source",
    "invalid_source",
    "invalid_timestamp",
    "missing",
    "pair_mismatch",
    "pair_unavailable",
    "pve_observation_unavailable",
    "route_failed",
    "sample_attempt_mismatch",
    "sample_gap",
    "sample_payload_changed",
    "sample_time_regressed",
    "site_cycle_unavailable",
    "site_sample_unavailable",
    "source_unavailable",
    "stale",
    "unreadable",
    "vm_observation_unavailable",
}
SHADOW_WINDOW_SECONDS = 604_800
SHADOW_PAIR_SKEW_SECONDS = 360
SHADOW_MAX_COUNT = 21_000


def project_service_health(summary: object, now: float) -> dict:
    reading = summary.get("service_health") if isinstance(summary, dict) else None
    if not isinstance(reading, dict) or reading.get("state") not in ("FRESH", "STALE"):
        return {"state": "UNAVAILABLE"}

    observed = reading.get("observed_at")
    if type(observed) is not int or not 0 < observed <= now + MAX_CLOCK_SKEW_SECONDS:
        return {"state": "UNAVAILABLE"}

    age = max(0, now - observed)
    timing = {"observed_at": observed, "age_seconds": int(age)}
    if reading["state"] == "STALE":
        return {"state": "STALE", **timing}

    entries = reading.get("endpoints")
    if not isinstance(entries, dict):
        return {"state": "UNAVAILABLE"}
    if not entries:
        count = reading.get("retired_count")
        if type(count) is not int or not 1 <= count <= 256:
            return {"state": "UNAVAILABLE"}
        if age > STALE_AFTER_SECONDS:
            return {"state": "STALE", **timing}
        return {"state": "FRESH", **timing, "endpoints": {}, "retired_count": count}

    endpoints = {}
    for endpoint_id, entry in entries.items():
        if not ENDPOINT_ID.fullmatch(endpoint_id) or not isinstance(entry, dict):
            return {"state": "UNAVAILABLE"}
        checks = entry.get("checks")
        if (
            not isinstance(checks, dict) or not checks or not checks.keys() <= CHECK_NAMES
            or ("tls_expiry" in checks and "https" not in checks)
            or any(
                not isinstance(value, str)
                or value not in (TLS_EXPIRY_RESULTS if name == "tls_expiry" else CHECK_RESULTS)
                for name, value in checks.items()
            )
        ):
            return {"state": "UNAVAILABLE"}
        status = "PASS" if all(value == "PASS" for value in checks.values()) else "DEGRADED"
        if entry.get("status") != status:
            return {"state": "UNAVAILABLE"}
        endpoint = {"status": status, "checks": checks}
        if "gateway_checks" in entry:
            gateway_checks = entry["gateway_checks"]
            if (
                "https" not in checks
                or not isinstance(gateway_checks, dict)
                or gateway_checks.keys() != {"liveness", "readiness"}
                or any(not isinstance(value, str) or value not in CHECK_RESULTS for value in gateway_checks.values())
                or (checks["https"] == "PASS" and any(value != "PASS" for value in gateway_checks.values()))
            ):
                return {"state": "UNAVAILABLE"}
            endpoint["gateway_checks"] = gateway_checks
        endpoints[endpoint_id] = endpoint

    if age > STALE_AFTER_SECONDS:
        return {"state": "STALE", **timing}
    return {"state": "FRESH", **timing, "endpoints": endpoints}


def role_timing(reading: object, timestamp_key: str, now: float) -> dict:
    state = reading.get("state") if isinstance(reading, dict) else None
    if state not in ROLE_STATES or state == "UNAVAILABLE":
        return {"state": "UNAVAILABLE"}
    if state == "CLOCK_SKEW":
        return {"state": state}

    stamp = reading.get(timestamp_key)
    if type(stamp) is not int or stamp <= 0:
        return {"state": "UNAVAILABLE"}
    if stamp > now + MAX_CLOCK_SKEW_SECONDS:
        return {"state": "CLOCK_SKEW"}

    age = max(0, now - stamp)
    if age > STALE_AFTER_SECONDS:
        state = "STALE"
    return {"state": state, timestamp_key: stamp, "age_seconds": int(age)}


def project_role_health(reading: object, now: float) -> dict:
    report = role_timing(reading, "published_at", now)
    if report["state"] not in ("FRESH", "STALE"):
        return report
    roles = reading.get("roles")
    if not isinstance(roles, dict):
        return report if report["state"] == "STALE" else {"state": "UNAVAILABLE"}

    ops = roles.get("infra-ops-01")
    ops_status = role_timing(ops, "sampled_at", now)
    if report["state"] == "FRESH" and ops_status["state"] == "FRESH":
        metrics = ops.get("metrics")
        if isinstance(metrics, dict) and all(
            type(metrics.get(name)) in (int, float) and 0 <= metrics[name] <= 100
            for name in ROLE_METRICS
        ):
            ops_status["metrics"] = {name: metrics[name] for name in ROLE_METRICS}

    network = roles.get("infra-net-01")
    if not isinstance(network, dict):
        network = {}
    attempt = network.get("latest_attempt")
    attempt_status = role_timing(attempt, "attempted_at", now)
    sample_status = role_timing(network.get("last_successful_sample"), "sampled_at", now)
    if attempt_status["state"] in ("FRESH", "STALE"):
        if attempt.get("result") in ("PASS", "FAILED"):
            attempt_status["result"] = attempt["result"]
        if attempt.get("path") in ROLE_PATHS:
            attempt_status["path"] = attempt["path"]

    if report["state"] == "STALE":
        for timing in (ops_status, attempt_status, sample_status):
            if timing["state"] == "FRESH":
                timing["state"] = "STALE"
    network_status = {
        "latest_attempt": attempt_status,
        "last_successful_sample": sample_status,
    }
    current_path = network.get("current_path")
    if (
        report["state"] == attempt_status["state"] == sample_status["state"] == "FRESH"
        and attempt_status.get("result") == "PASS"
        and current_path in ROLE_PATHS
        and attempt_status.get("path", current_path) == current_path
    ):
        network_status["current_path"] = current_path
        if "clock_synchronized" in network and (
            type(network["clock_synchronized"]) is bool or network["clock_synchronized"] is None
        ):
            network_status["clock_synchronized"] = network["clock_synchronized"]
        units = network.get("units")
        if isinstance(units, dict) and all(units.get(name) in UNIT_STATES for name in ROLE_UNITS):
            network_status["units"] = {name: units[name] for name in ROLE_UNITS}

    report["roles"] = {"infra-ops-01": ops_status, "infra-net-01": network_status}
    return report


def incident_timestamp(value: object) -> bool:
    return type(value) in (int, float) and 0 < value < 253_402_300_799


def project_incident_event(event: object, through: float) -> dict:
    if not isinstance(event, dict):
        raise ValueError("invalid incident event")
    kind, action, at, endpoint, check, reason = (
        event[key] for key in ("kind", "action", "at", "endpoint", "check", "reason")
    )
    if (action not in ("OPEN", "RESOLVE") or not incident_timestamp(at)
            or at > through or not isinstance(reason, str)):
        raise ValueError("invalid incident transition")
    if kind == "SERVICE":
        if check == INCIDENT_RESPIRE_CHECK:
            expected_reason = "PASS" if action == "RESOLVE" else "UNREADY"
            if endpoint != INCIDENT_RESPIRE_NODE or reason != expected_reason:
                raise ValueError("invalid Respire incident")
        elif check == INCIDENT_LISTENER_CHECK:
            expected_reason = "PASS" if action == "RESOLVE" else "LISTENER_REVIEW"
            if endpoint not in INCIDENT_LISTENER_NODES or reason != expected_reason:
                raise ValueError("invalid listener incident")
        elif (not isinstance(endpoint, str) or not ENDPOINT_ID.fullmatch(endpoint)
              or not isinstance(check, str) or check not in CHECK_NAMES
              or reason not in ({"PASS", "RETIRED"} if action == "RESOLVE"
                                else (TLS_EXPIRY_RESULTS if check == "tls_expiry" else CHECK_RESULTS) - {"PASS"})):
            raise ValueError("invalid service incident")
    elif (kind != "SOURCE" or endpoint is not None or check is not None
          or reason not in ({"FRESH"} if action == "RESOLVE" else INCIDENT_SOURCE_ERRORS)):
        raise ValueError("invalid source incident")
    return {"kind": kind, "action": action, "at": at, "endpoint": endpoint, "check": check, "reason": reason}


def project_incident_source(source: object, now: float) -> dict:
    if not isinstance(source, dict):
        raise ValueError("invalid incident source")
    status = source.get("status")
    observed = source.get("observed_at")
    if (not isinstance(status, str) or status not in INCIDENT_SOURCE_STATUSES
            or (observed is not None and not incident_timestamp(observed))):
        raise ValueError("invalid incident source")
    if observed is None:
        if status in ("FRESH", "DUPLICATE", "OUT_OF_ORDER", "STALE"):
            raise ValueError("missing source timestamp")
        return {"status": status}
    if observed > now + MAX_CLOCK_SKEW_SECONDS:
        return {"status": "CLOCK_SKEW"}
    age = max(0, now - observed)
    if age > STALE_AFTER_SECONDS and status in ("FRESH", "DUPLICATE"):
        status = "STALE"
    return {"status": status, "observed_at": observed, "age_seconds": int(age)}


def project_service_incidents(reading: object, now: float) -> dict:
    unavailable = {"mode": "shadow", "ledger_status": "UNAVAILABLE", "source": {"status": "UNKNOWN"}}
    if not isinstance(reading, dict) or reading.get("mode") != "shadow":
        return unavailable
    status = reading.get("ledger_status")
    if status == "UNAVAILABLE":
        error = reading.get("ledger_error")
        if error in ("MISSING", "UNREADABLE", "MALFORMED"):
            unavailable["ledger_error"] = error
        return unavailable
    if status == "CLOCK_SKEW":
        return {**unavailable, "ledger_status": status}
    updated = reading.get("updated_at")
    if status not in ("FRESH", "STALE") or not incident_timestamp(updated):
        return unavailable
    if updated > now + MAX_CLOCK_SKEW_SECONDS:
        return {**unavailable, "ledger_status": "CLOCK_SKEW"}
    age = max(0, now - updated)
    if age > STALE_AFTER_SECONDS:
        status = "STALE"
    try:
        counts = reading["counts"]
        events = reading["recent_events"]
        if (not isinstance(counts, dict)
                or any(type(counts.get(key)) is not int or not 0 <= counts[key] <= cap
                       for key, cap in (("open_service", INCIDENT_CHECK_LIMIT), ("open_source", 1), ("events", 128)))
                or not isinstance(events, list) or len(events) != min(12, counts["events"])):
            return unavailable
        through = min(updated + MAX_CLOCK_SKEW_SECONDS, now + MAX_CLOCK_SKEW_SECONDS)
        return {
            "mode": "shadow", "ledger_status": status, "updated_at": updated, "age_seconds": int(age),
            "source": project_incident_source(reading["source"], now),
            "counts": {key: counts[key] for key in ("open_service", "open_source", "events")},
            "recent_events": [project_incident_event(event, through) for event in events],
        }
    except (ValueError, TypeError, KeyError):
        return unavailable


def project_unit_service_health(reading: object, now: float) -> dict:
    unavailable = {"state": "UNAVAILABLE"}
    if (not isinstance(reading, dict) or reading.get("state") not in ("FRESH", "STALE")
            or reading.get("source") != "infra-ops-01" or reading.get("scope") != "unit-lan"):
        return unavailable
    observed = reading.get("observed_at")
    if type(observed) is not int or not 0 < observed <= now + MAX_CLOCK_SKEW_SECONDS:
        return unavailable
    age = max(0, now - observed)
    timing = {"source": "infra-ops-01", "scope": "unit-lan", "observed_at": observed, "age_seconds": int(age)}
    if reading["state"] == "STALE" or age > STALE_AFTER_SECONDS:
        return {"state": "STALE", **timing}

    hosts = reading.get("hosts")
    if not isinstance(hosts, dict) or hosts.keys() != set(UNIT_SERVICE_HOSTS):
        return unavailable
    projected = {}
    for host in UNIT_SERVICE_HOSTS:
        row = hosts[host]
        state = row.get("state") if isinstance(row, dict) else None
        if state in ("UP", "HTTP_ERROR"):
            code = row.get("http_code")
            if (type(code) is not int or (code != 0 and not 100 <= code <= 599)
                    or (state == "UP") != (200 <= code < 300)):
                return unavailable
            projected[host] = {"state": state, "http_code": code}
        elif state in ("UNREACHABLE", "UNKNOWN"):
            projected[host] = {"state": state}
        else:
            return unavailable
    return {"state": "FRESH", **timing, "hosts": projected}


def project_unit_endpoint_health(reading: object, now: float) -> dict:
    unavailable = {"state": "UNAVAILABLE"}
    metadata = {"schema": UNIT_ENDPOINT_SCHEMA, "source": UNIT_ENDPOINT_SOURCE}
    if not isinstance(reading, dict) or any(reading.get(key) != value for key, value in metadata.items()):
        return unavailable
    state = reading.get("state")
    keys = {"schema", "source", "state"}
    if state in ("STALE", "UNAVAILABLE") and reading.keys() == keys:
        return {"state": state, **metadata}
    if state not in ("FRESH", "STALE"):
        return unavailable
    keys.add("sampled_at")
    if state == "FRESH":
        keys.add("endpoints")
    if reading.keys() != keys:
        return unavailable

    sampled = reading["sampled_at"]
    if type(sampled) is not int or not 0 < sampled <= now + MAX_CLOCK_SKEW_SECONDS:
        return unavailable
    age = max(0, now - sampled)
    timing = {**metadata, "sampled_at": sampled, "age_seconds": int(age)}
    if state == "STALE":
        return {"state": "STALE", **timing}

    entries = reading["endpoints"]
    if not isinstance(entries, dict) or entries.keys() != set(UNIT_ENDPOINT_IDS):
        return unavailable
    projected = {}
    for endpoint_id in UNIT_ENDPOINT_IDS:
        row = entries[endpoint_id]
        if not isinstance(row, dict) or row.keys() != {"state", "reason"}:
            return unavailable
        status, reason = row["state"], row["reason"]
        if (not isinstance(status, str) or not isinstance(reason, str)
                or reason not in UNIT_ENDPOINT_REASONS.get(status, ())):
            return unavailable
        projected[endpoint_id] = {"state": status, "reason": reason}
    if age > STALE_AFTER_SECONDS:
        return {"state": "STALE", **timing}
    return {"state": "FRESH", **timing, "endpoints": projected}


def project_unit_endpoint_alerts(reading: object, now: float) -> dict:
    unavailable = {"state": "UNAVAILABLE"}
    metadata = {"schema": UNIT_ENDPOINT_ALERT_SCHEMA, "source": UNIT_ENDPOINT_SOURCE}
    if not isinstance(reading, dict) or any(reading.get(key) != value for key, value in metadata.items()):
        return unavailable
    state = reading.get("state")
    keys = {"schema", "source", "state"}
    if state == "UNAVAILABLE" and reading.keys() == keys:
        return {**metadata, "state": state}
    if state not in ("FRESH", "STALE"):
        return unavailable
    keys.add("observed_at")
    if state == "FRESH":
        keys.add("firing")
    if reading.keys() != keys:
        return unavailable
    stamp = reading["observed_at"]
    if type(stamp) is not int or not 0 < stamp <= now + MAX_CLOCK_SKEW_SECONDS:
        return unavailable
    timing = {**metadata, "observed_at": stamp}
    if state == "STALE":
        return {**timing, "state": "STALE"}
    firing = reading["firing"]
    if (not isinstance(firing, list) or len(firing) > len(UNIT_ENDPOINT_IDS)
            or any(type(endpoint) is not str or endpoint not in UNIT_ENDPOINT_IDS for endpoint in firing)
            or len(set(firing)) != len(firing)):
        return unavailable
    if now - stamp > STALE_AFTER_SECONDS:
        return {**timing, "state": "STALE"}
    firing_ids = [endpoint_id for endpoint_id in UNIT_ENDPOINT_IDS if endpoint_id in firing]
    return {**timing, "state": "FRESH", "firing": firing_ids}


M4_SHADOW_NODES = {
    "exec-host-01", "infra-net-01", "infra-ops-01", "vm-browser-01", "vm-code-01",
}
M4_SHADOW_FIELDS = {
    "version", "source", "central_source", "state", "observed_at", "authorizes_switch",
}
M4_SHADOW_CURRENT_FIELDS = M4_SHADOW_FIELDS | {"window_started_at", "cadence_seconds", "cycles", "nodes"}


def project_m4_shadow_diagnostics(data: object, now: float) -> dict:
    unavailable = {"state": "UNAVAILABLE"}
    if not isinstance(data, dict):
        return unavailable
    stamp = data.get("observed_at")
    if (type(data.get("version")) is not int or data["version"] != 1
            or data.get("source") != "infra-ops-01" or data.get("central_source") != "unit-mac-03"
            or data.get("authorizes_switch") is not False
            or type(stamp) is not int or not 0 < stamp < 253_402_300_799 or stamp > now + 15):
        return unavailable
    if data.get("state") == "STALE":
        return data if data.keys() == M4_SHADOW_FIELDS and now - stamp > STALE_AFTER_SECONDS else unavailable
    if data.get("state") not in ("OBSERVED", "DEGRADED") or data.keys() != M4_SHADOW_CURRENT_FIELDS:
        return unavailable
    window = data["window_started_at"]
    counts = data["cycles"]
    nodes = data["nodes"]
    if (type(window) is not int or not 0 < window <= stamp or data["cadence_seconds"] != 300
            or type(data["cadence_seconds"]) is not int
            or not isinstance(counts, dict) or counts.keys() != {"observed", "fully_paired", "missed"}
            or any(type(value) is not int or not 0 <= value < 2**53 for value in counts.values())
            or counts["fully_paired"] > counts["observed"]
            or not isinstance(nodes, dict) or nodes.keys() != M4_SHADOW_NODES
            or any(value not in ("PAIRED", "UNPAIRED") for value in nodes.values())):
        return unavailable
    latest_fully_paired = all(value == "PAIRED" for value in nodes.values())
    observed_window = latest_fully_paired and counts["missed"] == 0
    if (counts["observed"] < 1 or (latest_fully_paired and counts["fully_paired"] < 1)
            or (data["state"] == "OBSERVED") != observed_window):
        return unavailable
    base = {
        "version": 1, "source": "infra-ops-01", "central_source": "unit-mac-03",
        "observed_at": stamp, "authorizes_switch": False,
    }
    if now - stamp > STALE_AFTER_SECONDS:
        return {**base, "state": "STALE"}
    return {**base, "state": data["state"], "cadence_seconds": 300, "window_started_at": window,
            "cycles": counts, "nodes": nodes}


def project_derp_relay_health(data: object, now: float) -> dict:
    unavailable = {"state": "UNAVAILABLE"}
    if (not isinstance(data, dict) or data.get("schema") != DERP_RELAY_SCHEMA
            or data.get("source") != UNIT_ENDPOINT_SOURCE):
        return unavailable
    stamp = data.get("sampled_at")
    if type(stamp) is not int or not 0 < stamp <= now:
        return unavailable
    timing = {"schema": DERP_RELAY_SCHEMA, "source": UNIT_ENDPOINT_SOURCE, "sampled_at": stamp}
    stale = now - stamp > STALE_AFTER_SECONDS
    if data.get("state") == "STALE":
        if stale and data.keys() == {"state", "schema", "source", "sampled_at"}:
            return {"state": "STALE", **timing}
        return unavailable
    if (data.get("state") != "FRESH"
            or data.keys() != {"state", "schema", "source", "sampled_at", "map_status", "regions"}):
        return unavailable
    map_status, regions = data["map_status"], data["regions"]
    if (map_status not in DERP_RELAY_MAP_STATES
            or not isinstance(regions, dict) or regions.keys() != DERP_RELAY_REGIONS
            or any(value not in DERP_RELAY_RESULTS for value in regions.values())):
        return unavailable
    unconfirmed = sum(value == "NOT_CONFIRMED" for value in regions.values())
    if (map_status == "OK" and unconfirmed) or (map_status == "UNAVAILABLE" and unconfirmed != len(regions)):
        return unavailable
    if stale:
        return {"state": "STALE", **timing}
    return {"state": "FRESH", **timing, "map_status": map_status, "regions": regions}


def project_respire_backup(data: object, now: float) -> dict:
    unavailable = {"state": "UNAVAILABLE"}
    if (not isinstance(data, dict) or data.get("schema") != RESPIRE_BACKUP_SCHEMA
            or data.get("source") != UNIT_ENDPOINT_SOURCE):
        return unavailable
    stamp = data.get("sampled_at")
    if type(stamp) is not int or not 0 < stamp <= now:
        return unavailable
    timing = {"schema": RESPIRE_BACKUP_SCHEMA, "source": UNIT_ENDPOINT_SOURCE, "sampled_at": stamp}
    stale = now - stamp > STALE_AFTER_SECONDS
    if data.get("state") == "STALE":
        if stale and data.keys() == RESPIRE_BACKUP_TIMING_FIELDS | {"state"}:
            return {"state": "STALE", **timing}
        return unavailable
    if data.get("state") != "FRESH" or data.keys() != RESPIRE_BACKUP_FIELDS | {"state"}:
        return unavailable
    archive_status, archived = data["archive_status"], data["archived_at"]
    recovery_status, restored = data["recovery_status"], data["restored_at"]
    if archive_status in RESPIRE_ARCHIVE_PRESENT:
        if type(archived) is not int or not 0 < archived <= stamp:
            return unavailable
    elif archive_status not in RESPIRE_ARCHIVE_ABSENT or archived is not None:
        return unavailable
    if recovery_status in RESPIRE_RECOVERY_VERIFIED:
        if archived is None or type(restored) is not int or not 0 < restored <= stamp:
            return unavailable
        if recovery_status == "SAME_ARCHIVE" and restored < archived:
            return unavailable
    elif recovery_status != "NOT_VERIFIED" or restored is not None:
        return unavailable
    if stale:
        return {"state": "STALE", **timing}
    return {
        "state": "FRESH", **timing, "archive_status": archive_status, "archived_at": archived,
        "recovery_status": recovery_status, "restored_at": restored,
    }

def project_shadow_coverage(reading: object, now: float) -> dict:
    unavailable = {"state": "UNAVAILABLE"}
    metadata = {"scope": "partial", "source": "infra-ops-01", "central_source": "control-01"}
    if not isinstance(reading, dict) or any(reading.get(key) != value for key, value in metadata.items()):
        return unavailable
    state = reading.get("state")
    if state in ("STALE", "UNAVAILABLE"):
        return {"state": state, **metadata}
    if state not in ("FRESH", "DEGRADED"):
        return unavailable

    def timestamp(value):
        if value is not None and (not incident_timestamp(value) or value > now + MAX_CLOCK_SKEW_SECONDS):
            raise ValueError("invalid shadow timestamp")
        return value

    def reason(value):
        if value is not None and (not isinstance(value, str) or value not in SHADOW_REASONS):
            raise ValueError("invalid shadow reason")
        return value

    def count(value):
        if type(value) is not int or not 0 <= value <= SHADOW_MAX_COUNT:
            raise ValueError("invalid shadow count")
        return value

    def historical_counts(values):
        return {key: count(values[key]) for key in SHADOW_COUNT_FIELDS}

    def reason_counts(values):
        return {reason(key): count(value) for key, value in values.items()}

    try:
        observed = timestamp(reading["observed_at"])
        compared = timestamp(reading["compared_at"])
        if observed is None or (compared is not None and abs(compared - observed) > MAX_CLOCK_SKEW_SECONDS):
            return unavailable
        age = max(0, now - observed)
        base = {**metadata, "observed_at": observed, "compared_at": compared, "age_seconds": int(age)}
        stale = {"state": "STALE", **base}
        if age > STALE_AFTER_SECONDS:
            return stale

        hosts = reading["hosts"]
        coverage = reading["coverage"]
        history_rows = coverage["hosts"]
        if hosts.keys() != SHADOW_ROUTES.keys() or history_rows.keys() != SHADOW_ROUTES.keys():
            return unavailable
        projected = {}
        for host, routes in SHADOW_ROUTES.items():
            row = hosts[host]
            host_state, pair_state, route = row["state"], row["pair_state"], row["route"]
            site_at, m6_at = timestamp(row["observed_at"]), timestamp(row["m6_observed_at"])
            if (host_state not in ("SAMPLED", "UNAVAILABLE", "STALE")
                    or pair_state not in ("PAIRED", "UNPAIRED", "UNAVAILABLE")
                    or (route is not None and route not in routes)):
                return unavailable
            if host_state == "SAMPLED":
                if site_at is None or route is None:
                    return unavailable
                if now - site_at > STALE_AFTER_SECONDS:
                    return stale
            else:
                site_at, route = None, None
            if pair_state == "PAIRED":
                if site_at is None or m6_at is None or abs(site_at - m6_at) > SHADOW_PAIR_SKEW_SECONDS:
                    return unavailable
                if now - m6_at > STALE_AFTER_SECONDS:
                    return stale
            else:
                m6_at = None
            projected[host] = {
                "state": host_state, "reason": reason(row["reason"]), "observed_at": site_at, "route": route,
                "pair_state": pair_state, "pair_reason": reason(row["pair_reason"]), "m6_observed_at": m6_at,
            }

        counts = reading["counts"]
        sampled = sum(row["state"] == "SAMPLED" for row in projected.values())
        paired = sum(row["pair_state"] == "PAIRED" for row in projected.values())
        sampled_and_paired = sampled == paired == len(SHADOW_ROUTES)
        history = {host: historical_counts(history_rows[host]) for host in SHADOW_ROUTES}
        totals = historical_counts(coverage["totals"])
        all_hosts_have_pairs = sampled_and_paired and all(row["matched_pairs"] > 0 for row in history.values())
        if (state != ("FRESH" if sampled_and_paired else "DEGRADED")
                or count(counts["sampled_hosts"]) != sampled or count(counts["paired_hosts"]) != paired
                or type(coverage["window_seconds"]) is not int or coverage["window_seconds"] != SHADOW_WINDOW_SECONDS
                or coverage["has_pairs_for_all_hosts"] is not all_hosts_have_pairs
                or totals != {key: sum(row[key] for row in history.values()) for key in SHADOW_COUNT_FIELDS}):
            return unavailable
        return {
            "state": state, **base, "reason": reason(reading["reason"]),
            "comparison_reason": reason(reading["comparison_reason"]), "hosts": projected,
            "counts": {"sampled_hosts": sampled, "paired_hosts": paired,
                       "source_reasons": reason_counts(counts["source_reasons"]),
                       "pair_reasons": reason_counts(counts["pair_reasons"])},
            "coverage": {"started_at": timestamp(coverage["started_at"]), "window_seconds": SHADOW_WINDOW_SECONDS,
                         "has_pairs_for_all_hosts": all_hosts_have_pairs, "hosts": history, "totals": totals},
        }
    except (AttributeError, KeyError, TypeError, ValueError):
        return unavailable


def project_config_backup(reading: object, now: float) -> dict:
    unavailable = {"state": "UNAVAILABLE"}
    stale = {"state": "STALE"}
    if reading in (unavailable, stale):
        return reading
    if (
        not isinstance(reading, dict)
        or reading.keys() != {"state", "scope", "source", "observed_at", "attempted_at", "hosts"}
        or reading["state"] != "FRESH"
        or reading["scope"] != "configuration"
        or reading["source"] != "control-01"
    ):
        return unavailable

    def valid_time(value):
        return type(value) is int and 0 < value <= now + MAX_CLOCK_SKEW_SECONDS

    observed = reading["observed_at"]
    attempted = reading["attempted_at"]
    if not valid_time(observed) or (attempted is not None and not valid_time(attempted)):
        return unavailable
    if now - observed > STALE_AFTER_SECONDS:
        return stale

    hosts = reading["hosts"]
    if not isinstance(hosts, dict) or hosts.keys() != {"infra-ops-01", "infra-net-01"}:
        return unavailable
    projected = {}
    for host, row in hosts.items():
        if not isinstance(row, dict) or row.keys() != {"attempt", "archive", "last_good_at", "file_count", "late"}:
            return unavailable
        attempt, archive = row["attempt"], row["archive"]
        last_good, count, late = row["last_good_at"], row["file_count"], row["late"]
        if attempt not in ("PASS", "FAILED", "UNKNOWN") or (attempt != "UNKNOWN" and attempted is None):
            return unavailable
        if archive in ("VERIFIED", "OUTDATED"):
            if not valid_time(last_good) or type(count) is not int or not 1 <= count <= 160 or type(late) is not bool:
                return unavailable
            late = now - last_good > 93600
        elif archive not in ("MISSING", "INVALID") or any(value is not None for value in (last_good, count, late)):
            return unavailable
        projected[host] = {**row, "late": late}
    return {**reading, "hosts": projected}


def project_listener_inventory(reading: object, now: float) -> dict:
    unavailable = {"state": "UNAVAILABLE"}
    if (
        not isinstance(reading, dict) or reading.get("source") != "control-01"
        or reading.get("state") not in ("FRESH", "STALE")
    ):
        return unavailable

    observed = reading.get("observed_at")
    if type(observed) is not int or not 0 < observed <= now + MAX_CLOCK_SKEW_SECONDS:
        return unavailable
    age = max(0, now - observed)
    timing = {"source": "control-01", "observed_at": observed, "age_seconds": int(age)}
    if reading["state"] == "STALE" or age > STALE_AFTER_SECONDS:
        return {"state": "STALE", **timing}

    nodes = reading.get("nodes")
    if not isinstance(nodes, dict) or nodes.keys() != {"infra-ops-01", "infra-net-01"}:
        return unavailable

    def count(value):
        return type(value) is int and 0 <= value <= 65_535

    projected = {}
    for host, row in nodes.items():
        if not isinstance(row, dict):
            return unavailable
        status, registered, candidates = row.get("status"), row.get("registered"), row.get("candidates")
        if status not in ("PASS", "REVIEW", "UNDETERMINED") or not count(registered):
            return unavailable
        if status == "UNDETERMINED":
            if candidates is not None:
                return unavailable
        elif not count(candidates) or (status == "PASS" and candidates != 0):
            return unavailable
        projected[host] = {"status": status, "registered": registered, "candidates": candidates}

    verdict = "PASS" if all(row["status"] == "PASS" for row in projected.values()) else "REVIEW"
    if reading.get("verdict") != verdict:
        return unavailable
    return {"state": "FRESH", **timing, "verdict": verdict, "nodes": projected}


def project_x99_endpoint(reading: object, now: float) -> dict:
    unavailable = {"state": "UNAVAILABLE"}
    identity = {"schema": 1, "observer": "unit-ops-01", "asset": "unit-node-03", "transport": "unit-lan"}
    if (not isinstance(reading, dict) or type(reading.get("schema")) is not int
            or any(reading.get(key) != value for key, value in identity.items())):
        return unavailable
    stamp, state = reading.get("observed_at"), reading.get("state")
    if type(stamp) not in (int, float) or not 0 < stamp <= now + MAX_CLOCK_SKEW_SECONDS:
        return unavailable
    common = {*identity, "observed_at", "state"}
    age = max(0, now - stamp)
    timing = {**identity, "observed_at": stamp, "age_seconds": int(age)}
    if state == "STALE" and reading.keys() == common:
        return {"state": "STALE", **timing}
    reasons = ("VERIFIED", "IDENTITY", "TLS", "TRANSPORT", "HTTP_PROTOCOL", "HTTP_STATUS")
    if state != "FRESH" or reading.keys() != common | {"reason"} or reading["reason"] not in reasons:
        return unavailable
    if age > STALE_AFTER_SECONDS:
        return {"state": "STALE", **timing}
    return {"state": "FRESH", **timing, "reason": reading["reason"]}


X99_STORAGE_MAX_AGE = 720
X99_DRIVE_SLOTS = ("system", "mirror-1", "mirror-2", "archive", "nvme-quarantine")
X99_STORAGE_COUNTERS = {
    "pending": 2**64, "reallocated": 2**64, "uncorrectable": 2**64, "media_errors": 2**128,
}
X99_STORAGE_TEST_STATES = ("passed", "running", "failed_or_interrupted", "not_recorded")


def project_x99_drive(row: object) -> dict:
    unavailable = {"collection": "UNAVAILABLE"}
    if not isinstance(row, dict) or row.get("collection") != "SAMPLED":
        return unavailable
    projected = {"collection": "SAMPLED"}
    for field, choices in (
        ("smart_passed", (True, False)),
        ("test", X99_STORAGE_TEST_STATES),
        ("test_kind", ("short", "extended")),
    ):
        if field not in row:
            continue
        value = row[field]
        if type(value) is not type(choices[0]) or value not in choices:
            return unavailable
        projected[field] = value
    bounds = {
        "temperature_c": (-40, 120), "remaining_percent": (0, 100),
        **{field: (0, limit - 1) for field, limit in X99_STORAGE_COUNTERS.items()},
    }
    for field, (low, high) in bounds.items():
        if field not in row:
            continue
        value = row[field]
        if type(value) is not int or not low <= value <= high:
            return unavailable
        projected[field] = value
    if "remaining_percent" in projected and projected.get("test") != "running":
        return unavailable
    return projected


def project_x99_storage(reading: object, now: float) -> dict:
    unavailable = {"state": "UNAVAILABLE"}
    if not isinstance(reading, dict):
        return unavailable
    state, age = reading.get("state"), reading.get("age_seconds")
    if state not in ("FRESH", "STALE") or type(age) not in (int, float) or not 0 <= age <= now:
        return unavailable
    # A reports the actual source age, which includes both collection hops.
    timing = {"observed_at": now - age, "age_seconds": age}
    if state == "STALE":
        return {"state": "STALE", **timing}

    identity = {"observer": "unit-ops-01", "asset": "unit-node-03"}
    if any(reading.get(key) != value for key, value in identity.items()):
        return unavailable
    if age > X99_STORAGE_MAX_AGE:
        return {"state": "STALE", **timing}

    drives = reading.get("drives")
    if not isinstance(drives, dict) or drives.keys() != set(X99_DRIVE_SLOTS):
        return unavailable
    return {"state": "FRESH", **identity, **timing,
            "drives": {slot: project_x99_drive(drives[slot]) for slot in X99_DRIVE_SLOTS}}


X99_DIAGNOSTICS = {
    "x99_pve_endpoint": project_x99_endpoint,
    "x99_storage": project_x99_storage,
}


def project_summary(summary: object, now: float, service_available: bool = True) -> dict:
    result = project_service_health(summary, now)
    if not service_available:
        if result["state"] == "FRESH" and any("gateway_checks" in endpoint for endpoint in result["endpoints"].values()):
            result["summary_available"] = False
        else:
            result = {"state": "UNAVAILABLE"}
    if isinstance(summary, dict):
        for name, projector in X99_DIAGNOSTICS.items():
            if name in summary:
                result[name] = projector(summary[name], now)
    if isinstance(summary, dict) and "role_health" in summary:
        result["role_health"] = project_role_health(summary["role_health"], now)
    if isinstance(summary, dict) and "service_incidents" in summary:
        result["service_incidents"] = project_service_incidents(summary["service_incidents"], now)
    if isinstance(summary, dict) and "unit_service_health" in summary:
        result["unit_service_health"] = project_unit_service_health(summary["unit_service_health"], now)
    if (isinstance(summary, dict) and summary.get("source") == UNIT_ENDPOINT_SOURCE
            and "unit_endpoint_health" in summary):
        result["unit_endpoint_health"] = project_unit_endpoint_health(summary["unit_endpoint_health"], now)
    if (isinstance(summary, dict) and summary.get("source") == UNIT_ENDPOINT_SOURCE
            and "unit_endpoint_alerts" in summary):
        result["unit_endpoint_alerts"] = project_unit_endpoint_alerts(summary["unit_endpoint_alerts"], now)
    if (isinstance(summary, dict) and summary.get("source") == UNIT_ENDPOINT_SOURCE
            and "m4_shadow_diagnostics" in summary):
        result["m4_shadow_diagnostics"] = project_m4_shadow_diagnostics(summary["m4_shadow_diagnostics"], now)
    if (isinstance(summary, dict) and summary.get("source") == UNIT_ENDPOINT_SOURCE
            and "derp_relay_health" in summary):
        result["derp_relay_health"] = project_derp_relay_health(summary["derp_relay_health"], now)
    if (isinstance(summary, dict) and summary.get("source") == UNIT_ENDPOINT_SOURCE
            and "respire_backup" in summary):
        result["respire_backup"] = project_respire_backup(summary["respire_backup"], now)
    if isinstance(summary, dict) and "shadow_coverage" in summary:
        result["shadow_coverage"] = project_shadow_coverage(summary["shadow_coverage"], now)
    if isinstance(summary, dict) and "listener_inventory" in summary:
        result["listener_inventory"] = project_listener_inventory(summary["listener_inventory"], now)
    service_health = summary.get("service_health") if isinstance(summary, dict) else None
    if isinstance(service_health, dict) and "config_backup" in service_health:
        result["config_backup"] = project_config_backup(service_health["config_backup"], now)
    return result


def decode_json(body: bytes | bytearray) -> object:
    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    return json.loads(body, object_pairs_hook=unique_keys)


def useful_diagnostic(projected: dict) -> bool:
    incidents = projected.get("service_incidents", {})
    if incidents.get("ledger_status") in ("FRESH", "STALE", "CLOCK_SKEW") or incidents.get("ledger_error"):
        return True
    return projected.get("summary_available") is False or any(
        name not in ("unit_endpoint_health", "unit_endpoint_alerts", "m4_shadow_diagnostics",
                     "derp_relay_health", "respire_backup")
        and isinstance(section, dict)
        and section.get("state") not in (None, "UNAVAILABLE")
        for name, section in projected.items()
    )


async def fetch_https_projection(context: ssl.SSLContext) -> dict | None:
    """Return a projection, or None if a transport failure permits SSH recovery."""
    try:
        timeout = ClientTimeout(total=REQUEST_TIMEOUT_SECONDS)
        async with ClientSession(timeout=timeout, trust_env=False, auto_decompress=False) as session:
            async with session.get(
                SUMMARY_URL,
                allow_redirects=False,
                ssl=context,
                headers={"Accept": "application/json", "Accept-Encoding": "identity"},
            ) as response:
                status = response.status
                if 500 <= status < 600 and status != 503:
                    return None
                if status not in (200, 503) or (response.content_length or 0) > MAX_RESPONSE_BYTES:
                    return {"state": "UNAVAILABLE"}
                if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                    return {"state": "UNAVAILABLE"}
                body = bytearray()
                content_type = response.content_type
                async for chunk in response.content.iter_chunked(8192):
                    if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                        return {"state": "UNAVAILABLE"}
                    body.extend(chunk)
        if status == 503 and content_type != "application/json" and not body.lstrip().startswith(
            (b"{", b"[")
        ):
            return None
        summary = decode_json(body)
        if not isinstance(summary, dict):
            return {"state": "UNAVAILABLE"}
        projected = project_summary(summary, time.time(), status == 200)
        return projected if status == 200 or useful_diagnostic(projected) else None
    except ClientSSLError:
        return {"state": "UNAVAILABLE"}
    except (ClientConnectionError, asyncio.TimeoutError):
        return None
    except (ClientError, OSError, ValueError, RecursionError):
        return {"state": "UNAVAILABLE"}


def a_ssh_credentials(directory: Path) -> tuple[Path, bytes]:
    owner = os.getuid()
    identity = directory / "id_ed25519"
    dot_ssh = directory.parent.lstat()
    key_directory = directory.lstat()
    key = identity.lstat()
    if (
        directory.resolve(strict=True) != directory
        or not stat.S_ISDIR(dot_ssh.st_mode) or dot_ssh.st_uid != owner or dot_ssh.st_mode & 0o022
        or not stat.S_ISDIR(key_directory.st_mode) or key_directory.st_uid != owner
        or stat.S_IMODE(key_directory.st_mode) != 0o700
        or not stat.S_ISREG(key.st_mode) or key.st_uid != owner
        or stat.S_IMODE(key.st_mode) != 0o600 or key.st_nlink != 1
    ):
        raise ValueError("invalid A reader identity files")

    descriptor = os.open(directory / "known_hosts", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        pin = os.fstat(stream.fileno())
        if (not stat.S_ISREG(pin.st_mode) or pin.st_uid != owner or pin.st_nlink != 1
                or stat.S_IMODE(pin.st_mode) != 0o600):
            raise ValueError("invalid A reader trust file")
        entry = stream.read(1025)
    if len(entry) > 1024 or len(entry.splitlines()) != 1:
        raise ValueError("invalid A reader trust entry")
    host, algorithm, encoded_key = entry.split()
    key_blob = base64.b64decode(encoded_key, validate=True)
    if (host != A_SSH_ADDRESS.encode("ascii") or algorithm != b"ssh-ed25519"
            or hashlib.sha256(key_blob).hexdigest() != A_HOST_KEY_SHA256):
        raise ValueError("invalid A reader host key")
    return identity, b" ".join((host, algorithm, base64.b64encode(key_blob))) + b"\n"


async def fetch_a_summary() -> object:
    try:
        identity, trusted_entry = a_ssh_credentials(Path.home() / A_READER_DIRECTORY)
        # Trust only the verified entry for this invocation, even if the source file changes.
        with tempfile.NamedTemporaryFile(prefix="hawkui-a-known-hosts-", dir="/tmp") as pin:
            pin.write(trusted_entry)
            pin.flush()
            ssh_args = (*A_SSH_ARGS, "-i", str(identity), f"-oUserKnownHostsFile={pin.name}")
            return await fetch_ssh_json(A_SSH_TARGET, A_SUMMARY_COMMAND, ssh_args=ssh_args)
    except (OSError, ValueError, RuntimeError):
        return None


async def fetch_ssh_json(host: str, command: str, *, ssh_args: tuple[str, ...] = SSH_ARGS) -> object:
    process = None

    async def read_payload():
        nonlocal process
        process = await asyncio.create_subprocess_exec(
            *ssh_args, host, command, start_new_session=True, limit=MAX_RESPONSE_BYTES + 1,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        body = bytearray()
        while chunk := await process.stdout.read(8192):
            if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                return None
            body.extend(chunk)
        return decode_json(body) if await process.wait() == 0 else None

    async def reap():
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        while await process.stdout.read(8192):
            pass
        await process.wait()

    try:
        return await asyncio.wait_for(read_payload(), SSH_TIMEOUT_SECONDS)
    except (asyncio.TimeoutError, OSError, ValueError, RecursionError):
        return None
    finally:
        if process is not None and (process.returncode is None or not process.stdout.at_eof()):
            try:
                await asyncio.wait_for(reap(), 0.1)
            except (asyncio.TimeoutError, OSError):
                pass


def fresh_timestamp(value: object, now: float, max_age: int) -> bool:
    return (
        type(value) in (int, float) and 0 < value <= now + MAX_CLOCK_SKEW_SECONDS
        and now - value <= max_age
    )


def project_m6_probes(snapshot: object, now: float) -> dict:
    if (
        not isinstance(snapshot, dict) or type(snapshot.get("schema")) is not int
        or snapshot["schema"] != 1 or snapshot.get("observer") != "mini-home-01"
    ):
        return {"state": "UNAVAILABLE"}
    observed, entries = snapshot.get("observed_at"), snapshot.get("endpoints")
    if not fresh_timestamp(observed, now, STALE_AFTER_SECONDS) or not isinstance(entries, dict):
        return {"state": "UNAVAILABLE"}
    if any(
        not isinstance(entry, dict)
        or not fresh_timestamp(entry.get("observed_at"), now, STALE_AFTER_SECONDS)
        or entry["observed_at"] > observed + MAX_CLOCK_SKEW_SECONDS
        for entry in entries.values()
    ):
        return {"state": "UNAVAILABLE"}
    return project_service_health({
        "service_health": {"state": "FRESH", "observed_at": int(observed), "endpoints": entries},
    }, now)


def refresh_x99_storage_age(diagnostics: dict, now: float) -> None:
    reading = diagnostics.get("x99_storage", {})
    if reading.get("state") != "FRESH":
        return
    observed = reading["observed_at"]
    age = max(reading["age_seconds"], now - observed)
    if age > X99_STORAGE_MAX_AGE:
        diagnostics["x99_storage"] = {"state": "STALE", "observed_at": observed, "age_seconds": round(age, 1)}
    else:
        reading["age_seconds"] = round(age, 1)


def project_a_shadow_fallback(summary: object, now: float) -> dict:
    if not isinstance(summary, dict) or "shadow_coverage" not in summary:
        return {}
    main_fields = {"source", "stale", "state_ts"}
    missing_main = summary.get("status") == "unavailable" and main_fields.isdisjoint(summary)
    known_main = (
        "status" not in summary and summary.get("source") in ("control-01", UNIT_ENDPOINT_SOURCE)
        and type(summary.get("stale")) is bool
        and incident_timestamp(summary.get("state_ts"))
        and summary["state_ts"] <= now + MAX_CLOCK_SKEW_SECONDS
    )
    if not (missing_main or known_main):
        return {}
    shadow = project_shadow_coverage(summary["shadow_coverage"], now)
    if shadow["state"] == "UNAVAILABLE":
        return {}
    return {"summary_available": False, "shadow_coverage": shadow}


async def fetch_service_health(settings: object) -> dict:
    if not isinstance(settings, dict):
        return {"state": "UNAVAILABLE"}
    cert_path = settings.get("cert_path", "")
    if cert_path == "":
        return {"state": "DISABLED"}
    if not isinstance(cert_path, str):
        return {"state": "UNAVAILABLE"}
    try:
        if not Path(cert_path).is_file():
            return {"state": "UNAVAILABLE"}
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cafile=cert_path)
    except (OSError, ValueError):
        return {"state": "UNAVAILABLE"}

    projected = await fetch_https_projection(context)
    https_transport_failed = projected is None
    x99 = {}
    if projected is not None:
        x99 = {name: projected[name] for name in X99_DIAGNOSTICS if name in projected}
        existing = {key: value for key, value in projected.items() if key not in X99_DIAGNOSTICS}
        if (projected["state"] != "UNAVAILABLE" or useful_diagnostic(existing)
                or not any(reading["state"] in ("FRESH", "STALE") for reading in x99.values())):
            return projected
    a_summary = await fetch_a_summary()
    now = time.time()
    if isinstance(a_summary, dict):
        for name, projector in X99_DIAGNOSTICS.items():
            if name not in a_summary:
                continue
            reading = projector(a_summary[name], now)
            previous = x99.get(name)
            if previous is None or (
                reading["state"] in ("FRESH", "STALE")
                and reading["observed_at"] > previous.get("observed_at", -1)
            ):
                x99[name] = reading
    if (
        isinstance(a_summary, dict) and a_summary.get("source") == "unit-mac-03"
        and a_summary.get("stale") is False
        and fresh_timestamp(a_summary.get("state_ts"), now, SOURCE_STALE_AFTER_SECONDS)
    ):
        projected = project_summary(a_summary, now)
        if projected["state"] == "FRESH":
            refresh_x99_storage_age(x99, now)
            return {**projected, **x99, "access_path": "a-ssh"}
    m6_snapshot = await fetch_ssh_json("home-mac-01", M6_PROBES_COMMAND)
    now = time.time()
    refresh_x99_storage_age(x99, now)
    shadow = project_a_shadow_fallback(a_summary, now) if https_transport_failed else {}
    projected = {**project_m6_probes(m6_snapshot, now), **x99, **shadow}
    if projected["state"] == "FRESH":
        projected["access_path"] = "m6-ssh"
    return projected
