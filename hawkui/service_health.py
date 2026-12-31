"""Read the private operations summary and expose allowlisted observations."""
from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import signal
import ssl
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
A_SUMMARY_COMMAND = "/usr/bin/python3 -I -B -c " + shlex.quote(
    "import json, runpy, sys; "
    "module = runpy.run_path('/usr/local/libexec/work-agent/fleet-ops-health.py',"
    "run_name='__fleet_recovery__'); "
    "status, payload = module['response']('/summary', module['load_view']); "
    "sys.exit(1) if status != 200 else print(json.dumps(payload, allow_nan=False))"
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
INCIDENT_SERVICE_LIMIT = 256
INCIDENT_CHECK_LIMIT = INCIDENT_SERVICE_LIMIT + len(INCIDENT_LISTENER_NODES)
ROLE_STATES = ("FRESH", "STALE", "CLOCK_SKEW", "UNAVAILABLE")
ROLE_METRICS = ("cpu_used_pct", "mem_used_pct", "disk_used_pct")
ROLE_PATHS = ("lan", "tailnet")
ROLE_UNITS = ("nginx.service", "work-agent-dns-pilot.service", "tailscaled.service")
UNIT_STATES = ("active", "inactive", "failed", "transitioning", "unknown")
UNIT_SERVICE_HOSTS = ("exec-host-01", "vm-code-01", "vm-browser-01")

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


def project_endpoint_coverage(reading: dict, endpoints: dict) -> dict:
    """Project the existing inventory-derived lifecycle, never infer it from samples."""
    coverage = {
        "state": "UNKNOWN", "provenance": "unavailable",
        "expected_active": None, "observed_unique": len(endpoints),
        "missing_count": None, "unexpected_count": None, "retired_count": None,
    }
    if "lifecycle" not in reading:
        return coverage
    lifecycle = reading["lifecycle"]
    invalid = {**coverage, "state": "INVALID"}
    if not isinstance(lifecycle, dict) or lifecycle.keys() != {"active", "retired"}:
        return invalid
    active, retired = lifecycle["active"], lifecycle["retired"]
    if not all(isinstance(items, list) for items in (active, retired)):
        return invalid
    # Same bounds as tools/service_health.py's inventory lifecycle contract.
    if not 1 <= len(active) + len(retired) <= 256:
        return invalid
    if any(not isinstance(item, str) or not ENDPOINT_ID.fullmatch(item) for item in active + retired):
        return invalid
    if len(set(active + retired)) != len(active) + len(retired):
        return invalid
    expected, observed = set(active), set(endpoints)
    missing, unexpected = expected - observed, observed - expected
    return {
        "state": "INVALID" if unexpected else "PARTIAL" if missing else "COMPLETE",
        "provenance": "inventory_lifecycle",
        "expected_active": len(expected), "observed_unique": len(observed),
        "missing_count": len(missing), "unexpected_count": len(unexpected),
        "retired_count": len(retired),
    }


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
    endpoints = {}
    for endpoint_id, entry in entries.items():
        if not isinstance(endpoint_id, str) or not ENDPOINT_ID.fullmatch(endpoint_id) or not isinstance(entry, dict):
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
    coverage = project_endpoint_coverage(reading, endpoints)
    result = {"state": "FRESH", **timing, "endpoints": endpoints, "coverage": coverage,
              "ttl_seconds": STALE_AFTER_SECONDS}
    if not endpoints:
        # An empty observation with a valid lifecycle is evidence of missing
        # samples (or a retired-only scope), not an unavailable transport.
        if coverage["provenance"] == "inventory_lifecycle":
            if coverage["expected_active"] == 0:
                result["retired_count"] = coverage["retired_count"]
        elif "lifecycle" not in reading:
            count = reading.get("retired_count")
            if type(count) is not int or not 1 <= count <= 256:
                return {"state": "UNAVAILABLE"}
            # Legacy retired-only responses lack coverage provenance.
            result["retired_count"] = count
    return result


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
        if check == INCIDENT_LISTENER_CHECK:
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


def section_valid_until(result: dict) -> dict:
    """Conservative independent deadlines for projected read-only sections.

    Use only validated FRESH projection timestamps, never the core sample's
    time. A role report's earliest current child deadline bounds the report.
    """
    deadlines = {}
    for key in ("role_health", "unit_service_health", "listener_inventory"):
        section = result.get(key)
        if not isinstance(section, dict) or section.get("state") != "FRESH":
            continue
        if key == "role_health":
            stamps = [section.get("published_at")]
            roles = section.get("roles", {})
            ops = roles.get("infra-ops-01", {})
            network = roles.get("infra-net-01", {})
            for child, field in (
                (ops, "sampled_at"),
                (network.get("latest_attempt", {}), "attempted_at"),
                (network.get("last_successful_sample", {}), "sampled_at"),
            ):
                if child.get("state") == "FRESH":
                    stamps.append(child.get(field))
        else:
            stamps = [section.get("observed_at")]
        if all(type(stamp) is int and stamp > 0 for stamp in stamps):
            deadlines[key] = min(stamps) + STALE_AFTER_SECONDS
    return deadlines


def project_summary(summary: object, now: float, service_available: bool = True) -> dict:
    result = project_service_health(summary, now)
    if not service_available:
        if result["state"] == "FRESH" and any("gateway_checks" in endpoint for endpoint in result["endpoints"].values()):
            result["summary_available"] = False
        else:
            result = {"state": "UNAVAILABLE"}
    if isinstance(summary, dict) and "role_health" in summary:
        result["role_health"] = project_role_health(summary["role_health"], now)
    if isinstance(summary, dict) and "service_incidents" in summary:
        result["service_incidents"] = project_service_incidents(summary["service_incidents"], now)
    if isinstance(summary, dict) and "unit_service_health" in summary:
        result["unit_service_health"] = project_unit_service_health(summary["unit_service_health"], now)
    if isinstance(summary, dict) and "shadow_coverage" in summary:
        result["shadow_coverage"] = project_shadow_coverage(summary["shadow_coverage"], now)
    if isinstance(summary, dict) and "listener_inventory" in summary:
        result["listener_inventory"] = project_listener_inventory(summary["listener_inventory"], now)
    service_health = summary.get("service_health") if isinstance(summary, dict) else None
    if isinstance(service_health, dict) and "config_backup" in service_health:
        result["config_backup"] = project_config_backup(service_health["config_backup"], now)
    if any(key in result for key in ("role_health", "unit_service_health", "listener_inventory")):
        result["section_valid_until_epoch"] = section_valid_until(result)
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
        isinstance(section, dict) and section.get("state") not in (None, "UNAVAILABLE")
        for section in projected.values()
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


async def fetch_ssh_json(host: str, command: str) -> object:
    process = None

    async def read_payload():
        nonlocal process
        process = await asyncio.create_subprocess_exec(
            *SSH_ARGS, host, command, start_new_session=True, limit=MAX_RESPONSE_BYTES + 1,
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
    reading = {"state": "FRESH", "observed_at": int(observed), "endpoints": entries}
    if "lifecycle" in snapshot:
        reading["lifecycle"] = snapshot["lifecycle"]
    return project_service_health({"service_health": reading}, now)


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
    if projected is not None:
        return projected
    a_summary = await fetch_ssh_json("unit-ops-01", A_SUMMARY_COMMAND)
    now = time.time()
    if (
        isinstance(a_summary, dict) and a_summary.get("source") == "control-01"
        and a_summary.get("stale") is False
        and fresh_timestamp(a_summary.get("state_ts"), now, SOURCE_STALE_AFTER_SECONDS)
    ):
        projected = project_summary(a_summary, now)
        if projected["state"] == "FRESH":
            return {**projected, "access_path": "a-ssh"}
    m6_snapshot = await fetch_ssh_json("home-mac-01", M6_PROBES_COMMAND)
    projected = project_m6_probes(m6_snapshot, time.time())
    return {**projected, "access_path": "m6-ssh"} if projected["state"] == "FRESH" else projected
