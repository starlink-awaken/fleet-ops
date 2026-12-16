"""Read-only data collectors for World Observatory V0.2 Views A–F.

Fixes ALL Codex integration-review findings (HIGH-1, MED-1, MED-3) and upgrades
View C into Genesis Mission Control V0.2 (SDR-005 + TASK-REGISTRY + multi-node receipts).
Zero mock data is ever fabricated for live runtime state.
"""

from __future__ import annotations

import hashlib
import json
import math
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:  # pragma: no cover - optional on minimal stdlib-only worker nodes
    yaml = None  # type: ignore[assignment]

from world_observatory.collab_engine import scan_mailbox_roots
from world_observatory.decision_brief import build_creator_decision_brief
from world_observatory.knowledge_layer import build_knowledge_projection
from world_observatory.provenance import (
    age_seconds_from_dt,
    classify_freshness,
    iso_utc,
    make_envelope,
    parse_iso_timestamp,
    read_file_provenance,
    read_json_envelope,
)

# Pinned authoritative digests for immutable sealed Genesis evidence (MED-1)
MAX_SAFE_EPOCH_SECONDS = 253_402_300_799  # 9999-12-31T23:59:59Z, datetime's maximum UTC epoch.
SOURCE_TIME_AGE_TOLERANCE_S = 5  # Producer age is sampled before delivery; allow only transport/rounding drift.
MAX_INCIDENT_COUNT = 1_000_000  # Domain cap: an incident counter must remain a plausible bounded count.
MAX_SHADOW_COUNT = 21_000  # Fleet Ops SHADOW_MAX_COUNT; consumer never trusts unbounded upstream values.
SHADOW_REASON_CODES = frozenset({
    "central_host_unavailable", "central_invalid_file", "central_invalid_json", "central_missing",
    "central_time_mismatch", "central_unreadable", "clock_error", "clock_unverified", "cycle_mismatch",
    "incomplete_cycle", "invalid_a_envelope", "invalid_a_host", "invalid_a_identity", "invalid_b_envelope",
    "invalid_central_envelope", "invalid_central_source", "invalid_comparison", "invalid_exporter",
    "invalid_file", "invalid_json", "invalid_metrics", "invalid_pve_envelope", "invalid_pve_exporter",
    "invalid_route", "invalid_vm_envelope", "invalid_vm_exporter", "invalid_site", "invalid_site_source",
    "invalid_source", "invalid_timestamp", "missing", "pair_mismatch", "pair_unavailable",
    "pve_observation_unavailable", "route_failed", "sample_attempt_mismatch", "sample_gap",
    "sample_payload_changed", "sample_time_regressed", "site_cycle_unavailable", "site_sample_unavailable",
    "source_unavailable", "stale", "unreadable", "vm_observation_unavailable",
})
# PASS/OK/NORMAL/HEALTHY are retained only as explicit legacy healthy aliases;
# all other upstream state strings fail closed to UNKNOWN.
SHADOW_STATES = frozenset({"FRESH", "DEGRADED", "STALE", "UNAVAILABLE", "PASS", "OK", "NORMAL", "HEALTHY"})
HEALTH_STATE_CODES = frozenset({
    "FRESH", "STALE", "UNAVAILABLE", "DEGRADED", "ERROR", "DOWN", "FAIL", "FAILED", "UNHEALTHY",
    "INVALID", "OVERDUE", "UNREACHABLE", "NORMAL", "PASS", "PASSED", "HEALTHY", "OK",
})
INCIDENT_MODES = frozenset({"shadow"})
INCIDENT_LEDGER_STATES = frozenset({"FRESH", "STALE", "CLOCK_SKEW", "UNAVAILABLE"})
SHADOW_HOSTS = frozenset({"infra-ops-01", "infra-net-01", "exec-host-01", "vm-code-01", "vm-browser-01"})
SHADOW_HOST_STATES = frozenset({"SAMPLED", "UNAVAILABLE", "STALE"})
SHADOW_PAIR_STATES = frozenset({"PAIRED", "UNPAIRED", "UNAVAILABLE"})
SHADOW_COVERAGE_COUNT_FIELDS = (
    "site_paired_samples", "m6_paired_samples", "matched_pairs", "paired_cycles", "unpaired_cycles",
)
SHADOW_COVERAGE_WINDOW_SECONDS = 604_800
PINNED_DIGESTS = {
    "P04-OBS-O4-O5-history.json": "29cb6f9ac70d2907584ea8b8aaeb75e9afcdb15cda00258c0c081146a9286638",
    "P04-OBS-008-portfolio.json": "3cd61e9f5ec348bb9648aae1dedf84a9f882ac0b097f1dc8c55d95fc72550c8a",
    "P04-OFFICE-001-brief.json": "6109017b75bcfa4862974bb3a3dd351b99c603539ae1f278e0f2ab78d322e530",
    "P04-OBS-009-rollup-026.json": "68af207613f3b4e42b45c929a1cc55ef16c0d98003a101eda3b00cff907cf664",
    "studio-window-audit-0504Z.json": "e9401862743e6fc7d259814da3f179130958eb720cdd84a205295cff24ff5828",
}


def _reject_non_finite_json(token: str) -> Any:
    raise ValueError(f"Non-finite JSON constant not allowed: {token}")


def _probe_http(url: str, timeout: float = 2.0, parse_json: bool = True) -> tuple[int, Any, str | None]:
    req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.status
            raw = resp.read(2_097_152)
            if not parse_json:
                return status, raw.decode("utf-8", errors="replace"), None
            try:
                return status, json.loads(raw.decode("utf-8"), parse_constant=_reject_non_finite_json), None
            except (UnicodeDecodeError, ValueError) as exc:
                return status, None, f"Invalid JSON payload: {exc}"
    except urllib.error.HTTPError as exc:
        return exc.code, None, f"HTTP {exc.code}"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return 0, None, f"{exc.__class__.__name__}: {exc}"


def _parse_epoch_or_iso(raw: Any, now_dt: datetime) -> tuple[datetime | None, str | None]:
    """Parse Unix epoch (int/float, excluding bool) or ISO-8601 string into UTC datetime + ISO string.

    Fail-closed on malformed values or future skew > 5s.
    """
    dt: datetime | None = None
    if isinstance(raw, int) and not isinstance(raw, bool):
        if 0 < raw <= MAX_SAFE_EPOCH_SECONDS:
            try:
                dt = datetime.fromtimestamp(raw, tz=timezone.utc)
            except (OverflowError, OSError, ValueError):
                dt = None
    elif isinstance(raw, float):
        try:
            if math.isfinite(raw) and 0 < raw <= MAX_SAFE_EPOCH_SECONDS:
                dt = datetime.fromtimestamp(float(raw), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            dt = None
    elif isinstance(raw, str) and raw.strip():
        dt = parse_iso_timestamp(raw)
    if dt is None:
        return None, None
    if (dt - now_dt).total_seconds() > 5.0:
        return None, None
    return dt, dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_incident_count(raw: Any) -> tuple[int | None, str | None]:
    """Return a bounded incident count, failing closed for malformed or extreme values."""
    if raw is None:
        return None, "missing"
    if isinstance(raw, int) and not isinstance(raw, bool):
        if 0 <= raw <= MAX_INCIDENT_COUNT:
            return raw, None
        return None, "out_of_range"
    if isinstance(raw, float):
        if not math.isfinite(raw):
            return None, "non_finite"
        return None, "invalid"
    return None, "invalid"


def _bounded_count(raw: Any, maximum: int) -> int | None:
    """Return only a non-boolean integer in the declared domain count range."""
    if isinstance(raw, int) and not isinstance(raw, bool) and 0 <= raw <= maximum:
        return raw
    return None


def _safe_code(raw: Any, allowed: frozenset[str], *, unknown: str = "UNKNOWN") -> str:
    """Normalize a contracted source code without reflecting arbitrary upstream strings."""
    candidate = raw.strip().upper() if isinstance(raw, str) else ""
    return candidate if candidate in allowed else unknown


def _is_unrecognized_nonempty_code(raw: Any, allowed: frozenset[str]) -> bool:
    """Reject nonempty or non-string source codes outside the contracted vocabulary."""
    if raw is None:
        return False
    if not isinstance(raw, str):
        return True
    candidate = raw.strip().upper()
    return bool(candidate) and candidate not in allowed


def _sanitize_shadow_reason(raw: Any) -> tuple[str | None, int]:
    if raw is None:
        return None, 0
    if isinstance(raw, str) and raw in SHADOW_REASON_CODES:
        return raw, 0
    return None, 1


def _sanitize_reason_counts(raw: Any) -> tuple[dict[str, int], int]:
    """Preserve known reason counts; collapse unknown or malformed entries to an aggregate."""
    if not isinstance(raw, dict):
        return {}, 0 if raw is None else 1
    safe: dict[str, int] = {}
    unknown_count = 0
    for key, value in raw.items():
        if isinstance(key, str) and key in SHADOW_REASON_CODES:
            count = _bounded_count(value, MAX_SHADOW_COUNT)
            if count is not None:
                safe[key] = count
                continue
        unknown_count += 1
    return safe, unknown_count


def _source_timing(raw_observed: Any, raw_age: Any, stated: str) -> tuple[str | None, int | None, str]:
    """Preserve valid producer observation timing; absent or malformed timing stays UNKNOWN."""
    now_dt = datetime.now(timezone.utc)
    observed_dt, observed_iso = _parse_epoch_or_iso(raw_observed, now_dt)
    age = _bounded_count(raw_age, MAX_SAFE_EPOCH_SECONDS)
    if age is None and raw_age is None and observed_dt is not None:
        age = max(0, int((now_dt - observed_dt).total_seconds()))
    if stated in {"STALE", "CLOCK_SKEW", "UNAVAILABLE"}:
        if stated == "STALE" and observed_dt is not None and age is not None:
            return observed_iso, age, "STALE"
        return observed_iso, None if observed_dt is None or age is None else age, "UNKNOWN"
    if observed_dt is None or age is None:
        return observed_iso, None, "UNKNOWN"
    if raw_age is not None:
        derived_age = max(0, int((now_dt - observed_dt).total_seconds()))
        if abs(age - derived_age) > SOURCE_TIME_AGE_TOLERANCE_S:
            return observed_iso, None, "UNKNOWN"
    return observed_iso, age, classify_freshness(age, 600)


def _sanitize_source_time(raw: Any) -> tuple[str | None, bool]:
    """Return a valid source observation time without replacing it with consumer request time."""
    if raw is None:
        return None, False
    _dt, observed_iso = _parse_epoch_or_iso(raw, datetime.now(timezone.utc))
    return observed_iso, observed_iso is not None


def _sanitize_shadow_hosts(raw: Any) -> tuple[dict[str, dict[str, str | None]] | None, int, bool]:
    """Retain contracted host facts while requiring the producer's complete route key set."""
    if raw is None:
        return None, 0, False
    if not isinstance(raw, dict):
        return None, 1, False
    safe: dict[str, dict[str, str | None]] = {}
    unknown_count = 0
    complete = set(raw) == SHADOW_HOSTS
    for host, row in raw.items():
        if host not in SHADOW_HOSTS or not isinstance(row, dict):
            unknown_count += 1
            complete = False
            continue
        state = _safe_code(row.get("state"), SHADOW_HOST_STATES)
        pair_state = _safe_code(row.get("pair_state"), SHADOW_PAIR_STATES)
        reason, unknown_reason = _sanitize_shadow_reason(row.get("reason"))
        pair_reason, unknown_pair_reason = _sanitize_shadow_reason(row.get("pair_reason"))
        observed_at_utc, observed_valid = _sanitize_source_time(row.get("observed_at"))
        m6_observed_at_utc, m6_observed_valid = _sanitize_source_time(row.get("m6_observed_at"))
        required_fields = {"state", "reason", "observed_at", "pair_state", "pair_reason", "m6_observed_at"}
        row_complete = required_fields.issubset(row)
        if state == "SAMPLED":
            row_complete = row_complete and observed_valid
        elif row.get("observed_at") is not None:
            row_complete = False
        if pair_state == "PAIRED":
            row_complete = row_complete and observed_valid and m6_observed_valid
        elif row.get("m6_observed_at") is not None:
            row_complete = False
        if state == "UNKNOWN" or pair_state == "UNKNOWN" or unknown_reason or unknown_pair_reason or not row_complete:
            complete = False
        safe[host] = {
            "state": state,
            "pair_state": pair_state,
            "reason": reason,
            "pair_reason": pair_reason,
            "observed_at_utc": observed_at_utc,
            "m6_observed_at_utc": m6_observed_at_utc,
        }
        unknown_count += unknown_reason + unknown_pair_reason
    return safe, unknown_count, complete and set(safe) == SHADOW_HOSTS


def _sanitize_shadow_coverage(raw: Any) -> tuple[dict[str, Any] | None, bool]:
    """Preserve the bounded producer coverage range only when its full nested contract is present."""
    if not isinstance(raw, dict):
        return None, False
    required_fields = {"started_at", "window_seconds", "has_pairs_for_all_hosts", "hosts", "totals"}
    if not required_fields.issubset(raw):
        return None, False
    started_at_utc, started_at_valid = _sanitize_source_time(raw.get("started_at"))
    window_seconds = _bounded_count(raw.get("window_seconds"), MAX_SAFE_EPOCH_SECONDS)
    has_pairs_for_all_hosts = raw.get("has_pairs_for_all_hosts")
    history_raw = raw.get("hosts")
    totals_raw = raw.get("totals")
    if (
        not started_at_valid
        or window_seconds != SHADOW_COVERAGE_WINDOW_SECONDS
        or type(has_pairs_for_all_hosts) is not bool
        or not isinstance(history_raw, dict)
        or set(history_raw) != SHADOW_HOSTS
        or not isinstance(totals_raw, dict)
    ):
        return None, False
    history: dict[str, dict[str, int]] = {}
    for host in SHADOW_HOSTS:
        row = history_raw.get(host)
        if not isinstance(row, dict) or not set(SHADOW_COVERAGE_COUNT_FIELDS).issubset(row):
            return None, False
        sanitized = {field: _bounded_count(row.get(field), MAX_SHADOW_COUNT) for field in SHADOW_COVERAGE_COUNT_FIELDS}
        if any(value is None for value in sanitized.values()):
            return None, False
        history[host] = sanitized  # type: ignore[assignment]
    if not set(SHADOW_COVERAGE_COUNT_FIELDS).issubset(totals_raw):
        return None, False
    totals = {field: _bounded_count(totals_raw.get(field), MAX_SHADOW_COUNT) for field in SHADOW_COVERAGE_COUNT_FIELDS}
    if any(value is None for value in totals.values()):
        return None, False
    return {
        "started_at_utc": started_at_utc,
        "window_seconds": window_seconds,
        "has_pairs_for_all_hosts": has_pairs_for_all_hosts,
        "hosts": history,
        "totals": totals,
    }, True


def _sanitize_shadow_counts(raw: Any) -> tuple[dict[str, Any] | None, int, int]:
    """Require the producer's nested count object; do not synthesize zeroes for absent values."""
    if not isinstance(raw, dict):
        return None, 0, 0
    sampled = _bounded_count(raw.get("sampled_hosts"), MAX_SHADOW_COUNT)
    paired = _bounded_count(raw.get("paired_hosts"), MAX_SHADOW_COUNT)
    source_reasons, unknown_source_reasons = _sanitize_reason_counts(raw.get("source_reasons"))
    pair_reasons, unknown_pair_reasons = _sanitize_reason_counts(raw.get("pair_reasons"))
    if sampled is None or paired is None or "source_reasons" not in raw or "pair_reasons" not in raw:
        return None, unknown_source_reasons, unknown_pair_reasons
    return {
        "sampled_hosts": sampled,
        "paired_hosts": paired,
        "source_reasons": source_reasons,
        "pair_reasons": pair_reasons,
    }, unknown_source_reasons, unknown_pair_reasons


def _evaluate_fleet_service_health(
    sh_data: dict[str, Any],
    *,
    now_dt: datetime,
    threshold_s: int = 600,
) -> dict[str, Any]:
    """Unified fail-closed evaluator for Fleet Ops /api/service-health (View A & View B parity).

    Separates HTTP transport reachability from upstream payload health, nested degradation,
    and source observation freshness. HTTP 200 alone NEVER produces NORMAL/FRESH/age=0.
    """
    raw_top_state = sh_data.get("state")
    raw_top_status = sh_data.get("status")
    top_state = _safe_code(raw_top_state, HEALTH_STATE_CODES)
    top_status = _safe_code(raw_top_status, HEALTH_STATE_CODES).lower()
    unrecognized_source_semantics = (
        _is_unrecognized_nonempty_code(raw_top_state, HEALTH_STATE_CODES)
        or _is_unrecognized_nonempty_code(raw_top_status, HEALTH_STATE_CODES)
    )
    degraded_tokens = {"degraded", "error", "down", "fail", "failed", "unhealthy", "invalid", "overdue", "unreachable", "unavailable"}
    healthy_tokens = {"", "ok", "pass", "passed", "healthy", "normal", "fresh"}

    # 1. Parse source timestamp (Unix epoch observed_at or ISO ts/generated_at)
    src_dt: datetime | None = None
    src_iso: str | None = None
    for candidate in (sh_data.get("observed_at"), sh_data.get("observed_at_epoch"), sh_data.get("ts"), sh_data.get("generated_at")):
        if candidate is not None:
            src_dt, src_iso = _parse_epoch_or_iso(candidate, now_dt)
            # Do not let a legacy timestamp mask an explicitly invalid or
            # future preferred timestamp. Fall back only when a field is absent.
            break

    # 2. Parse source age (age_seconds preferred, then age_s, else derived from source timestamp)
    sh_age: int | None = None
    derived_age: int | None = None
    age_timestamp_mismatch = False
    if src_dt is not None:
        derived_age = int((now_dt - src_dt).total_seconds())
    non_finite_age = False
    non_integral_age = False
    age_out_of_range = False
    age_raw = sh_data.get("age_seconds")
    if age_raw is None:
        age_raw = sh_data.get("age_s")
    if isinstance(age_raw, int) and not isinstance(age_raw, bool):
        if age_raw > MAX_SAFE_EPOCH_SECONDS:
            age_out_of_range = True
        else:
            sh_age = age_raw if age_raw >= 0 else None
    elif isinstance(age_raw, float):
        if not math.isfinite(age_raw):
            non_finite_age = True
            sh_age = None
        elif age_raw > MAX_SAFE_EPOCH_SECONDS:
            age_out_of_range = True
        elif not age_raw.is_integer():
            non_integral_age = True
        else:
            sh_age = int(age_raw) if age_raw >= 0 else None
    elif age_raw is None and derived_age is not None:
        sh_age = derived_age if derived_age >= 0 else None
    if sh_age is not None and derived_age is not None and age_raw is not None:
        # The source age is sampled before delivery. Allow only small
        # transport/rounding drift; conflicting clocks fail closed.
        if abs(sh_age - max(0, derived_age)) > SOURCE_TIME_AGE_TOLERANCE_S:
            age_timestamp_mismatch = True
            sh_age = None

    # 3. Freshness classification (UNAVAILABLE or non-finite age fails closed to UNKNOWN/age=None)
    is_unavailable = top_state == "UNAVAILABLE" or top_status == "unavailable"
    if unrecognized_source_semantics:
        sh_fresh = "UNKNOWN"
    elif is_unavailable or non_finite_age or non_integral_age or age_out_of_range or age_timestamp_mismatch:
        sh_age = None
        sh_fresh = "UNKNOWN"
    elif src_dt is None:
        # A reported duration without a valid source observation time is not
        # enough to assert freshness; never promote it to NORMAL/FRESH.
        sh_age = None
        sh_fresh = "UNKNOWN"
    elif bool(sh_data.get("stale")) or top_state == "STALE" or top_status == "stale":
        sh_fresh = "STALE"
    else:
        sh_fresh = classify_freshness(sh_age, threshold_s)

    # 4. Detect top-level & nested subsystem degradations / incidents
    reasons: list[str] = []
    if age_timestamp_mismatch:
        reasons.append(
            f"age_timestamp_mismatch(reported={age_raw}, derived={max(0, derived_age or 0)}, tolerance=5s)"
        )
    if age_out_of_range:
        reasons.append("age_seconds=out_of_range")
    if non_integral_age:
        reasons.append("age_seconds=non_integral")
    if non_finite_age:
        reasons.append("age_seconds=non_finite")
    if is_unavailable:
        reasons.append("top_state=UNAVAILABLE")
    elif top_state.lower() in degraded_tokens and top_state != "STALE":
        reasons.append(f"state={top_state}")
    if sh_data.get("ok") is False:
        reasons.append("ok=false(error=UPSTREAM_REPORTED)")
    if top_status in degraded_tokens and not is_unavailable:
        reasons.append(f"status={top_status}")
    if sh_data.get("alerts"):
        reasons.append(f"alerts={len(sh_data['alerts']) if isinstance(sh_data['alerts'], (list, dict)) else 1}")
    if sh_data.get("failed_services"):
        reasons.append(f"failed_services={len(sh_data['failed_services']) if isinstance(sh_data['failed_services'], (list, dict)) else 1}")

    shadow_summary: dict[str, Any] | None = None
    sc = sh_data.get("shadow_coverage")
    if isinstance(sc, dict):
        sc_state = _safe_code(sc.get("state") or sc.get("status"), SHADOW_STATES)
        sc_reason, unknown_reason_count = _sanitize_shadow_reason(sc.get("reason"))
        comparison_reason, unknown_comparison_reason_count = _sanitize_shadow_reason(sc.get("comparison_reason"))
        counts, unknown_source_reason_count, unknown_pair_reason_count = _sanitize_shadow_counts(sc.get("counts"))
        hosts, unknown_host_fact_count, hosts_complete = _sanitize_shadow_hosts(sc.get("hosts"))
        coverage, coverage_complete = _sanitize_shadow_coverage(sc.get("coverage"))
        sc_observed_at, sc_age, sc_freshness = _source_timing(sc.get("observed_at"), sc.get("age_seconds"), sc_state)
        shadow_summary = {
            "state": sc_state,
            "reason": sc_reason,
            "comparison_reason": comparison_reason,
            "observed_at_utc": sc_observed_at,
            "age_seconds": sc_age,
            "freshness": sc_freshness,
            "counts": counts,
            "hosts": hosts,
            "hosts_complete": hosts_complete,
            "coverage": coverage,
            "coverage_complete": coverage_complete,
            "unknown_reason_count": unknown_reason_count,
            "unknown_comparison_reason_count": unknown_comparison_reason_count,
            "unknown_source_reason_count": unknown_source_reason_count,
            "unknown_pair_reason_count": unknown_pair_reason_count,
            "unknown_host_fact_count": unknown_host_fact_count,
        }
        if sc_state.lower() not in healthy_tokens:
            detail = f"shadow_coverage={sc_state}"
            if counts is not None:
                detail += f" ({counts['paired_hosts']}/{counts['sampled_hosts']} paired)"
            if sc_reason:
                detail += f" [{sc_reason}]"
            reasons.append(detail)
        if counts is None:
            reasons.append("shadow_coverage.counts=UNKNOWN")
        if not hosts_complete:
            reasons.append("shadow_coverage.hosts=UNKNOWN")
        if not coverage_complete:
            reasons.append("shadow_coverage.coverage=UNKNOWN")
        if unknown_reason_count:
            reasons.append(f"shadow_coverage.unknown_reason_count={unknown_reason_count}")
        if unknown_comparison_reason_count:
            reasons.append(f"shadow_coverage.unknown_comparison_reason_count={unknown_comparison_reason_count}")
        if unknown_source_reason_count:
            reasons.append(f"shadow_coverage.unknown_source_reason_count={unknown_source_reason_count}")
        if unknown_pair_reason_count:
            reasons.append(f"shadow_coverage.unknown_pair_reason_count={unknown_pair_reason_count}")
        if unknown_host_fact_count:
            reasons.append(f"shadow_coverage.unknown_host_fact_count={unknown_host_fact_count}")
        if sc_freshness == "UNKNOWN":
            reasons.append("shadow_coverage.freshness=UNKNOWN")

    incidents_summary: dict[str, Any] | None = None
    inc = sh_data.get("service_incidents")
    if isinstance(inc, dict):
        counts = inc.get("counts")
        incident_count_fields = ("open_service", "open_source", "events")
        complete_incident_counts = isinstance(counts, dict) and all(field in counts for field in incident_count_fields)
        raw_open_svc = counts.get("open_service") if isinstance(counts, dict) else None
        raw_open_src = counts.get("open_source") if isinstance(counts, dict) else None
        raw_events = counts.get("events") if isinstance(counts, dict) else None
        open_svc, open_svc_error = _parse_incident_count(raw_open_svc)
        open_src, open_src_error = _parse_incident_count(raw_open_src)
        events, events_error = _parse_incident_count(raw_events)
        mode = inc.get("mode") if inc.get("mode") in INCIDENT_MODES else "UNKNOWN"
        ledger_status = _safe_code(inc.get("ledger_status"), INCIDENT_LEDGER_STATES)
        inc_updated_at, inc_age, inc_freshness = _source_timing(inc.get("updated_at"), inc.get("age_seconds"), ledger_status)
        incident_counts = None if not complete_incident_counts or any(
            value is not None for value in (open_svc_error, open_src_error, events_error)
        ) else {"open_service": open_svc, "open_source": open_src, "events": events}
        incidents_summary = {
            "mode": mode,
            "ledger_status": ledger_status,
            "updated_at_utc": inc_updated_at,
            "age_seconds": inc_age,
            "freshness": inc_freshness,
            "counts": incident_counts,
        }
        if mode == "UNKNOWN" and inc.get("mode") is not None:
            reasons.append("service_incidents.mode=UNKNOWN")
        if not complete_incident_counts:
            reasons.append("service_incidents.counts=UNKNOWN")
        elif open_svc_error:
            reasons.append(f"service_incidents.open_service={open_svc_error}")
        if isinstance(counts, dict) and open_src_error:
            reasons.append(f"service_incidents.open_source={open_src_error}")
        if isinstance(counts, dict) and events_error:
            reasons.append(f"service_incidents.events={events_error}")
        if ledger_status in {"STALE", "CLOCK_SKEW", "UNAVAILABLE", "UNKNOWN"}:
            reasons.append(f"service_incidents.ledger_status={ledger_status}")
        if inc_freshness == "UNKNOWN":
            reasons.append("service_incidents.freshness=UNKNOWN")
        if incident_counts is not None and ((open_svc or 0) > 0 or (open_src or 0) > 0):
            reasons.append(f"service_incidents(open_service={open_svc}, open_source={open_src})")

    for sub_key in ("m4_shadow_diagnostics", "config_backup", "respire_backup", "unit_service_health"):
        sub = sh_data.get(sub_key)
        if isinstance(sub, dict):
            st = _safe_code(sub.get("state") or sub.get("status"), HEALTH_STATE_CODES)
            if st and st.lower() not in healthy_tokens:
                reasons.append(f"{sub_key}={st}")
        elif isinstance(sub, str):
            st = _safe_code(sub, HEALTH_STATE_CODES)
            if st.lower() not in healthy_tokens:
                reasons.append(f"{sub_key}={st}")

    uea = sh_data.get("unit_endpoint_alerts")
    if isinstance(uea, dict):
        firing = uea.get("firing")
        if (isinstance(firing, (int, float)) and firing > 0) or (isinstance(firing, list) and len(firing) > 0) or (firing is True):
            cnt = len(firing) if isinstance(firing, list) else firing
            reasons.append(f"unit_endpoint_alerts.firing={cnt}")

    endpoints = sh_data.get("endpoints")
    if isinstance(endpoints, dict):
        bad_endpoint_count = 0
        for _ep_name, ep_val in endpoints.items():
            if isinstance(ep_val, dict):
                st = str(ep_val.get("status") or ep_val.get("state") or "").strip()
                if st and st.lower() not in healthy_tokens:
                    bad_endpoint_count += 1
        if bad_endpoint_count:
            reasons.append(f"endpoints_degraded(count={bad_endpoint_count})")

    services_list = sh_data.get("services")
    if isinstance(services_list, list):
        bad_service_count = sum(
            1
            for s in services_list
            if isinstance(s, dict) and str(s.get("status") or s.get("state") or "").lower() in degraded_tokens
        )
        if bad_service_count:
            reasons.append(f"services_degraded(count={bad_service_count})")

    # 5. State composition (anomaly/error never masked by FRESH or STALE)
    if unrecognized_source_semantics:
        sh_state = "UNKNOWN"
        sh_note = "HawkUI service-health source state/status unrecognized (fail-closed UNKNOWN)"
    elif non_finite_age or non_integral_age or age_out_of_range:
        sh_state = "ERROR"
        reason = "non-finite" if non_finite_age else "non-integral" if non_integral_age else "out-of-range"
        sh_note = f"HawkUI service-health invalid {reason} age_seconds (fail-closed ERROR/UNKNOWN)"
    elif reasons:
        sh_state = "ANOMALY"
        sh_note = f"HawkUI service-health degraded ({sh_fresh}): " + "; ".join(reasons[:5])
    elif sh_fresh == "STALE":
        sh_state = "STALE"
        sh_note = f"HawkUI service-health payload exceeded {threshold_s}s freshness threshold"
    elif sh_fresh == "UNKNOWN":
        sh_state = "UNKNOWN"
        sh_note = "HawkUI service-health HTTP 200, but source age/timestamp absent or invalid (freshness UNKNOWN)"
    else:
        sh_state = "NORMAL"
        sh_note = "Live read-only service health healthy and fresh"

    return {
        "state": sh_state,
        "freshness": sh_fresh,
        "age_seconds": sh_age,
        "source_time_utc": src_iso,
        "freshness_threshold_s": threshold_s,
        "note": sh_note,
        "degradation_summary": {
            "source_state": top_state or "UNKNOWN",
            "source_status": top_status.upper() or "UNKNOWN",
            "degradation_reasons": reasons[:8],
            "shadow_coverage": shadow_summary,
            "service_incidents": incidents_summary,
        },
    }


def _probe_service_liveness(
    name: str,
    url: str,
    *,
    role: str,
    enable_live_http: bool,
    parse_json: bool = True,
) -> dict[str, Any]:
    now_dt = datetime.now(timezone.utc)
    now_str = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    if not enable_live_http:
        return make_envelope(
            state="UNKNOWN",
            source=url,
            data={"name": name, "role": role, "http_status": None},
            observed_at=now_str,
            freshness="UNKNOWN",
            note="Live HTTP probe skipped (offline/test mode)",
        )
    code, body, err = _probe_http(url, timeout=2.0, parse_json=parse_json)
    if code == 0:
        return make_envelope(
            state="MISSING",
            source=url,
            data={"name": name, "role": role, "http_status": 0},
            observed_at=now_str,
            freshness="MISSING",
            evidence_refs=[url],
            note=f"No listener / connection failed: {err}",
        )
    if code != 200 or (parse_json and body is None):
        return make_envelope(
            state="ERROR",
            source=url,
            data={"name": name, "role": role, "http_status": code},
            observed_at=now_str,
            freshness="UNKNOWN",
            evidence_refs=[url],
            note=f"Upstream error ({code}): {err}",
        )
    if urllib.parse.urlsplit(url).path.rstrip("/").endswith("/api/service-health"):
        if not isinstance(body, dict):
            return make_envelope(
                state="ERROR",
                source=url,
                data={"name": name, "role": role, "http_status": 200},
                observed_at=now_str,
                source_time_utc=None,
                freshness="UNKNOWN",
                age_seconds=None,
                freshness_threshold_s=600,
                evidence_refs=[url],
                note=f"HawkUI service-health invalid JSON payload type ({type(body).__name__}, expected object)",
            )
        ev = _evaluate_fleet_service_health(body, now_dt=now_dt, threshold_s=600)
        return make_envelope(
            state=ev["state"],
            source=url,
            data={
                "name": name,
                "role": role,
                "http_status": 200,
                "degradation_summary": ev["degradation_summary"],
            },
            observed_at=now_str,
            source_time_utc=ev["source_time_utc"],
            freshness=ev["freshness"],
            age_seconds=ev["age_seconds"],
            freshness_threshold_s=ev["freshness_threshold_s"],
            evidence_refs=[url],
            note=ev["note"],
        )
    state = "NORMAL"
    note = "HTTP 200 OK"
    if isinstance(body, dict):
        if body.get("ok") is False:
            state = "ANOMALY"
            note = f"Service reported ok=false: {body.get('error')}"
        elif body.get("data_quality") == "partial":
            state = "ANOMALY"
            note = f"Partial/degraded: {', '.join(body.get('degraded_reasons') or [])}"
        elif isinstance(body.get("bos_registry"), dict) and (body["bos_registry"].get("broken_count") or 0) > 0:
            state = "ANOMALY"
            note = f"Healthy HTTP 200, but {body['bos_registry']['broken_count']} broken BOS URIs"
    # main 侧 d27341c 移植（Track-B LOW 发现整改："freshness UNKNOWN → NORMAL"）：
    # HTTP 200 只证明**服务在响应**，不证明**数据新鲜**。此前无条件写
    # freshness="FRESH", age_seconds=0, source_time_utc=now 属 fail-open——
    # 把未知的采集时刻伪造成"刚刚"。现按上游是否给出源时间戳分开处理：
    #   有源时间戳 → 用真实 age 分类；无 → freshness 记 UNKNOWN，不冒充 FRESH。
    source_time = None
    age_s: int | None = None
    if isinstance(body, dict):
        for key in ("ts", "generated_at", "observed_at", "timestamp", "source_time_utc"):
            value = body.get(key)
            if value:
                source_time = str(value)
                break
    if source_time is not None:
        age_s = age_seconds_from_dt(parse_iso_timestamp(source_time))
        fresh = classify_freshness(age_s, 600)
        if fresh == "UNKNOWN":
            note = f"{note}; 源时间戳无法解析"
    else:
        fresh = "UNKNOWN"
        note = f"{note}; 上游未提供源时间戳，数据新鲜度不可判定"

    return make_envelope(
        state=state,
        source=url,
        data={"name": name, "role": role, "http_status": 200, "summary": body if isinstance(body, dict) else "ok"},
        observed_at=now_str,
        source_time_utc=source_time,
        freshness=fresh,
        age_seconds=age_s,
        freshness_threshold_s=600,
        evidence_refs=[url],
        note=note,
    )


def collect_dag(genesis_root: Path) -> dict[str, Any]:
    path = genesis_root / "genesis-collaboration/status/work-package-dag.yaml"
    raw, meta = read_file_provenance(
        path,
        display_source="genesis-collaboration/status/work-package-dag.yaml",
        freshness_threshold_s=86_400,
    )
    if raw is None:
        return make_envelope(
            state=meta["state"],
            source=meta["source"],
            data=None,
            observed_at=meta["observed_at"],
            freshness=meta["freshness"],
            note=meta["note"],
        )
    if yaml is None:
        return make_envelope(
            state="ERROR",
            source=meta["source"],
            data=None,
            observed_at=meta["observed_at"],
            source_time_utc=meta["source_time_utc"],
            freshness="UNKNOWN",
            sha256=meta["sha256"],
            evidence_refs=[meta["source"]],
            note="PyYAML is not installed in this Python runtime; YAML DAG parsing skipped",
        )
    try:
        parsed = yaml.safe_load(raw.decode("utf-8"))
    except Exception as exc:
        return make_envelope(
            state="ERROR",
            source=meta["source"],
            data=None,
            observed_at=meta["observed_at"],
            sha256=meta["sha256"],
            note=f"YAML parse error: {exc}",
        )
    # MED-3 fix: reject syntactically valid non-mapping YAML (scalar/list/None) cleanly as ERROR
    if not isinstance(parsed, dict):
        return make_envelope(
            state="ERROR",
            source=meta["source"],
            data=None,
            observed_at=meta["observed_at"],
            source_time_utc=meta["source_time_utc"],
            freshness="UNKNOWN",
            sha256=meta["sha256"],
            evidence_refs=[meta["source"]],
            note=f"Invalid DAG YAML root type: expected mapping, got {type(parsed).__name__}",
        )

    wps = parsed.get("work_packages") or []
    items = []
    if isinstance(wps, list):
        for w in wps:
            if not isinstance(w, dict):
                continue
            items.append(
                {
                    "id": w.get("id") or w.get("work_package"),
                    "track": w.get("track"),
                    "status": w.get("status") or w.get("state") or "UNKNOWN",
                    "owner": w.get("owner") or w.get("lead"),
                    "latest_live_evidence": w.get("latest_live_evidence"),
                    "latest_live_review_evidence": w.get("latest_live_review_evidence"),
                    "summary": (w.get("summary") or w.get("current_state") or "")[:240],
                }
            )
    elif isinstance(wps, dict):
        for wid, w in wps.items():
            if not isinstance(w, dict):
                continue
            items.append(
                {
                    "id": wid,
                    "track": w.get("track"),
                    "status": w.get("status") or w.get("state") or "UNKNOWN",
                    "owner": w.get("owner") or w.get("lead"),
                    "latest_live_evidence": w.get("latest_live_evidence"),
                    "latest_live_review_evidence": w.get("latest_live_review_evidence"),
                    "summary": (w.get("summary") or w.get("current_state") or "")[:240],
                }
            )
    return make_envelope(
        state="EMPTY" if not items else meta["state"],
        source=meta["source"],
        data={
            "updated_at": str(parsed.get("updated_at") or ""),
            "authority": parsed.get("authority"),
            "projection_only": parsed.get("projection_only", True),
            "work_packages": items,
            "global_gates": parsed.get("global_gates") or {},
        },
        observed_at=meta["observed_at"],
        source_time_utc=meta["source_time_utc"],
        freshness=meta["freshness"],
        age_seconds=meta["age_seconds"],
        freshness_threshold_s=meta["freshness_threshold_s"],
        sha256=meta["sha256"],
        evidence_refs=[meta["source"]],
        note="DAG projection parsed read-only; authoritative Task/Grant/Claim remains in the OMO tasks store",
    )


def collect_task_registry(genesis_root: Path) -> dict[str, Any]:
    path = genesis_root / "genesis-collaboration/TASK-REGISTRY.yaml"
    raw, meta = read_file_provenance(
        path,
        display_source="genesis-collaboration/TASK-REGISTRY.yaml",
        freshness_threshold_s=86_400,
    )
    if raw is None:
        return make_envelope(
            state=meta["state"],
            source=meta["source"],
            data=None,
            observed_at=meta["observed_at"],
            freshness=meta["freshness"],
            note=meta["note"],
        )
    if yaml is None:
        return make_envelope(
            state="ERROR",
            source=meta["source"],
            data=None,
            observed_at=meta["observed_at"],
            source_time_utc=meta["source_time_utc"],
            freshness="UNKNOWN",
            sha256=meta["sha256"],
            evidence_refs=[meta["source"]],
            note="PyYAML is not installed in this Python runtime; TASK-REGISTRY YAML parsing skipped",
        )
    try:
        parsed = yaml.safe_load(raw.decode("utf-8"))
    except Exception as exc:
        return make_envelope(state="ERROR", source=meta["source"], data=None, note=f"YAML parse error: {exc}")
    if not isinstance(parsed, dict):
        return make_envelope(state="ERROR", source=meta["source"], data=None, note="TASK-REGISTRY root must be mapping")
    entries = parsed.get("entries") or []
    if not isinstance(entries, list):
        return make_envelope(state="ERROR", source=meta["source"], data=None, note="TASK-REGISTRY entries must be list")
    omo_tasks_prefix = str(Path.home() / "Workspace/.omo/tasks")
    formal_omo = [
        e
        for e in entries
        if isinstance(e, dict)
        and (
            str(e.get("source", "")).startswith(omo_tasks_prefix)
            or str(e.get("source", "")).startswith("~/Workspace/.omo/tasks")
        )
    ]
    dev_track = [e for e in entries if isinstance(e, dict) and e not in formal_omo]
    return make_envelope(
        state="EMPTY" if not entries else meta["state"],
        source=meta["source"],
        data={
            "authority": parsed.get("authority"),
            "authority_uri": parsed.get("authority_uri"),
            "updated_at": str(parsed.get("updated_at") or ""),
            "formal_omo_tasks": formal_omo,
            "isolated_dev_track_tasks": dev_track,
            "total": len(entries),
        },
        observed_at=meta["observed_at"],
        source_time_utc=meta["source_time_utc"],
        freshness=meta["freshness"],
        age_seconds=meta["age_seconds"],
        freshness_threshold_s=meta["freshness_threshold_s"],
        sha256=meta["sha256"],
        evidence_refs=[meta["source"]],
        note="Formal OMO tasks and isolated development tracks explicitly separated",
    )


def collect_view_a_overview(genesis_root: Path, *, enable_live_http: bool = True) -> dict[str, Any]:
    """View A: World Overview (phase, capabilities, risks, decisions, service health)."""
    dag_env = collect_dag(genesis_root)
    office_env = read_json_envelope(
        genesis_root / "round4/evidence/P04-OFFICE-001-brief.json",
        display_source="round4/evidence/P04-OFFICE-001-brief.json",
        sealed_historical=True,
        expected_sha256=PINNED_DIGESTS["P04-OFFICE-001-brief.json"],
    )
    cap_env = read_json_envelope(
        genesis_root / "genesis-collaboration/evidence/agy-00-capability-readback-20261206T1826CST.json",
        display_source="genesis-collaboration/evidence/agy-00-capability-readback-20261206T1826CST.json",
        freshness_threshold_s=86_400,
    )
    services = [
        _probe_service_liveness(
            "HawkUI-Fleet", "http://127.0.0.1:3000/api/service-health", role="设备与服务实时监控", enable_live_http=enable_live_http
        ),
        _probe_service_liveness(
            "OMOStation Cockpit", "http://127.0.0.1:8090/api/health/summary", role="系统健康与驾驶舱", enable_live_http=enable_live_http
        ),
        _probe_service_liveness(
            "Agora BOS Bus", "http://127.0.0.1:7431/health", role="服务总线与审计链", enable_live_http=enable_live_http
        ),
        _probe_service_liveness(
            "KOS Knowledge Index", "http://127.0.0.1:8766/api/v1/stats", role="知识检索索引", enable_live_http=enable_live_http
        ),
        _probe_service_liveness(
            "Legacy Preview 18629", "http://127.0.0.1:18629/api/world/progress-rollup", role="历史 O1-O8 观察台入口", enable_live_http=enable_live_http
        ),
        _probe_service_liveness(
            "Legacy Desk 18631", "http://127.0.0.1:18631/desk.json", role="历史 Track-B 协作面板", enable_live_http=enable_live_http
        ),
    ]
    decision_brief = build_creator_decision_brief(genesis_root)

    # HIGH-1 FIX: Never coerce UNKNOWN freshness into NORMAL!
    compute_staleness: dict[str, Any]
    if enable_live_http:
        c_code, c_data, c_err = _probe_http("http://127.0.0.1:8090/api/compute/status")
        if c_code == 200 and isinstance(c_data, dict):
            summary = c_data.get("summary") if isinstance(c_data.get("summary"), dict) else {}
            gen_raw = summary.get("generated_at")
            gen_dt = parse_iso_timestamp(gen_raw if isinstance(gen_raw, str) else None)
            age_s = age_seconds_from_dt(gen_dt)
            fresh = classify_freshness(age_s, 86_400)
            if fresh == "STALE":
                c_state = "STALE"
                c_note = "Cockpit compute summary exceeded 24h freshness threshold"
            elif fresh == "UNKNOWN":
                c_state = "UNKNOWN"
                c_note = "Cockpit compute summary HTTP 200, but generated_at is absent, malformed, or future (freshness UNKNOWN)"
            else:
                c_state = "NORMAL"
                c_note = "Cockpit compute summary within 24h freshness threshold"
            compute_staleness = make_envelope(
                state=c_state,
                source="http://127.0.0.1:8090/api/compute/status",
                data={"generated_at": gen_raw, "entry_count": summary.get("entry_count")},
                source_time_utc=gen_raw if isinstance(gen_raw, str) and gen_dt is not None else None,
                freshness=fresh,
                age_seconds=age_s,
                freshness_threshold_s=86_400,
                evidence_refs=["http://127.0.0.1:8090/api/compute/status"],
                note=c_note,
            )
        else:
            compute_staleness = make_envelope(
                state="MISSING" if c_code == 0 else "ERROR",
                source="http://127.0.0.1:8090/api/compute/status",
                data=None,
                freshness="MISSING" if c_code == 0 else "UNKNOWN",
                note=f"Compute status probe failed ({c_code}): {c_err}",
            )
    else:
        compute_staleness = make_envelope(
            state="UNKNOWN",
            source="http://127.0.0.1:8090/api/compute/status",
            data=None,
            freshness="UNKNOWN",
            note="Live HTTP probe skipped (offline/test mode)",
        )

    return {
        "observed_at": iso_utc(),
        "phase": {
            "stage": "Genesis P0.4+ · SDR-005 (Track-A Codex + Track-B-AGY Round 2)",
            "formal_d0": "UNKNOWN / UNSIGNED",
            "t00_to_t07": "ALL_UNKNOWN",
            "observatory_mode": "STRICTLY_READ_ONLY_LOOPBACK_V02",
        },
        "architecture_roles": {
            "world_observatory": "创造者统一世界语义读面（A–F 六大视图 + 7 态诚实语义 + 证据链）",
            "hawkui_fleet": "物理节点、网络与服务实时采集与诊断面（3000 只读数据源）",
            "omostation_cockpit": "eCOS 内核治理、任务与底层服务驾驶舱（8090 控制/诊断面）",
            "creator_lab": "物理分离的 opt-in 本地思想/研究实验工具（不挂入只读观察台写路由）",
        },
        "services": services,
        "cockpit_compute_freshness": compute_staleness,
        "dag": dag_env,
        "creator_office": office_env,
        "agy_capability": cap_env,
        "pending_decisions": decision_brief,
    }


def collect_view_b_topology(genesis_root: Path, *, enable_live_http: bool = True) -> dict[str, Any]:
    """View B: Device & Resource Topology (HawkUI live relay + Studio model window + Mac-04)."""
    now_str = iso_utc()
    if enable_live_http:
        ov_code, ov_data, ov_err = _probe_http("http://127.0.0.1:3000/api/overview")
        if ov_code == 200 and isinstance(ov_data, dict):
            hosts_raw = ov_data.get("hosts") or []
            iter_hosts = list(hosts_raw.values()) if isinstance(hosts_raw, dict) else list(hosts_raw)
            hosts = []
            for h in iter_hosts:
                if not isinstance(h, dict):
                    continue
                hosts.append(
                    {
                        "id": h.get("id") or h.get("access_name") or h.get("name"),
                        "name": h.get("display_name") or h.get("name") or h.get("id"),
                        "site": h.get("zone") or h.get("site") or h.get("location") or "unknown",
                        "role": h.get("role") or h.get("tier") or "unknown",
                        "status": h.get("state") or h.get("status") or "unknown",
                        "cpu_pct": h.get("cpu_used_pct") if "cpu_used_pct" in h else h.get("cpu_pct"),
                        "mem_pct": h.get("mem_used_pct") if "mem_used_pct" in h else h.get("mem_pct"),
                        "uptime_s": h.get("uptime_s"),
                        "panic_count_24h": h.get("panic_count_24h"),
                    }
                )
            hosts.sort(key=lambda x: (str(x["site"]), str(x["id"])))
            age_raw = ov_data.get("age_s")
            age_s: int | None = None
            if isinstance(age_raw, (int, float)) and not isinstance(age_raw, bool):
                age_s = int(age_raw) if age_raw >= 0 else None
            elif age_raw is None:
                ts_dt = parse_iso_timestamp(str(ov_data.get("ts") or ""))
                age_s = age_seconds_from_dt(ts_dt)
            stale_flag = bool(ov_data.get("stale"))
            fresh = "STALE" if stale_flag else classify_freshness(age_s, 600)
            if not hosts:
                ov_state = "EMPTY"
            elif fresh == "STALE":
                ov_state = "STALE"
            elif fresh == "UNKNOWN":
                ov_state = "UNKNOWN"
            else:
                ov_state = "NORMAL"
            fleet_env = make_envelope(
                state=ov_state,
                source="http://127.0.0.1:3000/api/overview",
                data={
                    "collector": ov_data.get("collector"),
                    "host_count": len(hosts),
                    "up_count": sum(1 for h in hosts if str(h["status"]).lower() in ("up", "online", "ok")),
                    "down_count": sum(1 for h in hosts if str(h["status"]).lower() in ("down", "offline", "error")),
                    "fleet_alerts_count": len(ov_data.get("fleet_alerts") or []),
                    "hosts": hosts,
                },
                observed_at=now_str,
                source_time_utc=str(ov_data.get("ts") or "") or None,
                freshness=fresh,
                age_seconds=age_s,
                freshness_threshold_s=600,
                evidence_refs=["http://127.0.0.1:3000/api/overview"],
                note="Live read-only relay from HawkUI-Fleet (state/freshness derived from validated age_s and payload)",
            )
        else:
            fleet_env = make_envelope(
                state="MISSING" if ov_code == 0 else "ERROR",
                source="http://127.0.0.1:3000/api/overview",
                data=None,
                observed_at=now_str,
                freshness="MISSING" if ov_code == 0 else "UNKNOWN",
                note=f"HawkUI overview unavailable ({ov_code}): {ov_err}",
            )

        sh_code, sh_data, sh_err = _probe_http("http://127.0.0.1:3000/api/service-health")
        if sh_code == 200 and isinstance(sh_data, dict):
            ev = _evaluate_fleet_service_health(sh_data, now_dt=datetime.now(timezone.utc), threshold_s=600)
            svc_env = make_envelope(
                state=ev["state"],
                source="http://127.0.0.1:3000/api/service-health",
                data={
                    "http_status": 200,
                    "source_state": ev["degradation_summary"]["source_state"],
                    "source_status": ev["degradation_summary"]["source_status"],
                    "degradation_summary": ev["degradation_summary"],
                },
                observed_at=now_str,
                source_time_utc=ev["source_time_utc"],
                freshness=ev["freshness"],
                age_seconds=ev["age_seconds"],
                freshness_threshold_s=ev["freshness_threshold_s"],
                evidence_refs=["http://127.0.0.1:3000/api/service-health"],
                note=ev["note"],
            )
        else:
            svc_env = make_envelope(
                state="MISSING" if sh_code == 0 else "ERROR",
                source="http://127.0.0.1:3000/api/service-health",
                data=None,
                observed_at=now_str,
                freshness="MISSING" if sh_code == 0 else "UNKNOWN",
                note=f"HawkUI service-health unavailable ({sh_code}): {sh_err}",
            )
    else:
        fleet_env = make_envelope(
            state="UNKNOWN",
            source="http://127.0.0.1:3000/api/overview",
            data=None,
            observed_at=now_str,
            freshness="UNKNOWN",
            note="Live HTTP relay disabled (offline/test mode)",
        )
        svc_env = make_envelope(
            state="UNKNOWN",
            source="http://127.0.0.1:3000/api/service-health",
            data=None,
            observed_at=now_str,
            freshness="UNKNOWN",
            note="Live HTTP relay disabled (offline/test mode)",
        )

    mac04_readback = read_json_envelope(
        genesis_root / "genesis-collaboration/evidence/unit-mac-04-current-readback-20261206T174208CST.json",
        display_source="genesis-collaboration/evidence/unit-mac-04-current-readback-20261206T174208CST.json",
        freshness_threshold_s=86_400,
    )
    mac04_rc_raw, mac04_rc_meta = read_file_provenance(
        genesis_root / "round4/mac04-panic-rootcause-20261206.md",
        display_source="round4/mac04-panic-rootcause-20261206.md",
        freshness_threshold_s=86_400,
    )
    mac04_rootcause_env = make_envelope(
        state=mac04_rc_meta["state"],
        source=mac04_rc_meta["source"],
        data={
            "summary": (
                "mini 独立复核（12-06 17:48 CST）＋ P04-FLEET-001 三道防线（18:0x/19:4x）："
                "7 次 watchdog 内核 panic 源于多模型并发加载换页风暴；现已完成源头关断 + omlx_loadplan.py 预算闸 + panic_guard 巡检（15/15 UP）。"
            )
            if mac04_rc_raw
            else None,
            "bytes": len(mac04_rc_raw) if mac04_rc_raw else 0,
        },
        observed_at=mac04_rc_meta["observed_at"],
        source_time_utc=mac04_rc_meta["source_time_utc"],
        freshness=mac04_rc_meta["freshness"],
        age_seconds=mac04_rc_meta["age_seconds"],
        freshness_threshold_s=mac04_rc_meta["freshness_threshold_s"],
        sha256=mac04_rc_meta["sha256"],
        evidence_refs=[mac04_rc_meta["source"], "round4/tasks/P04-FLEET-001.md"],
        note="Independent root-cause + 3-layer panic_guard status",
    )

    studio_audit = read_json_envelope(
        genesis_root / "round3/observation/studio/evidence/window-audit-through-0504Z-20261205-r1/audit.json",
        display_source="round3/observation/studio/evidence/window-audit-through-0504Z-20261205-r1/audit.json",
        sealed_historical=True,
        expected_sha256=PINNED_DIGESTS["studio-window-audit-0504Z.json"],
    )

    return {
        "observed_at": now_str,
        "fleet_overview": fleet_env,
        "service_health": svc_env,
        "mac04_readback": mac04_readback,
        "mac04_rootcause": mac04_rootcause_env,
        "studio_model_window": studio_audit,
    }


def collect_view_c_command(genesis_root: Path) -> dict[str, Any]:
    """View C: Genesis Mission Control V0.2 (Codex, AGY, Grok, Orca, Multi-Node, Mailboxes, DAG, TASK-REGISTRY)."""
    now_str = iso_utc()
    mailbox_roots = [
        ("genesis-collaboration/mailbox", genesis_root / "genesis-collaboration/mailbox"),
        ("round4/collaboration/mailbox", genesis_root / "round4/collaboration/mailbox"),
    ]
    mb_reconcile = scan_mailbox_roots(mailbox_roots)
    dag_env = collect_dag(genesis_root)
    task_reg_env = collect_task_registry(genesis_root)
    orca_disp = read_json_envelope(
        genesis_root / "genesis-collaboration/evidence/sdr005-orca-prior-task-final-readback-20261206.json",
        display_source="genesis-collaboration/evidence/sdr005-orca-prior-task-final-readback-20261206.json",
        freshness_threshold_s=86_400,
    )
    if orca_disp["state"] == "MISSING":
        orca_disp = read_json_envelope(
            genesis_root / "genesis-collaboration/evidence/orca-optimization-disposition-20261206T1814CST.json",
            display_source="genesis-collaboration/evidence/orca-optimization-disposition-20261206T1814CST.json",
            freshness_threshold_s=86_400,
        )
    cap_env = read_json_envelope(
        genesis_root / "genesis-collaboration/evidence/agy-00-capability-readback-20261206T1826CST.json",
        display_source="genesis-collaboration/evidence/agy-00-capability-readback-20261206T1826CST.json",
        freshness_threshold_s=86_400,
    )
    mini_receipt = read_json_envelope(
        genesis_root / "genesis-collaboration/evidence/agy-02-second-node-mini-home-01-engineering-receipt-20261206T1838CST.json",
        display_source="genesis-collaboration/evidence/agy-02-second-node-mini-home-01-engineering-receipt-20261206T1838CST.json",
        freshness_threshold_s=86_400,
    )
    multinode_r2 = read_json_envelope(
        genesis_root / "genesis-collaboration/evidence/agy-b2-02-multinode-parallel-receipt-20261206.json",
        display_source="genesis-collaboration/evidence/agy-b2-02-multinode-parallel-receipt-20261206.json",
        freshness_threshold_s=86_400,
    )

    cap_data = cap_env["data"] or {}
    cap_obs = cap_data.get("observed_at_utc") or cap_env["source_time_utc"]
    orca_data = orca_disp["data"] or {}
    orca_obs = orca_data.get("observed_at") or orca_data.get("observed_at_end") or orca_disp["source_time_utc"]
    codex_msgs = [m for m in mb_reconcile.get("agy_codex_messages") or [] if m.get("from", "").startswith("codex")]
    latest_codex_ts = codex_msgs[-1]["created_at"] if codex_msgs else None
    agy_msgs = [m for m in mb_reconcile.get("agy_codex_messages") or [] if m.get("from", "").startswith("agy")]
    latest_agy_ts = agy_msgs[-1]["created_at"] if agy_msgs else None

    agents_roster = [
        {
            "agent_id": "codex-track-a",
            "role": "Track-A 总体架构、核心治理与集成负责人",
            "runtime": "codex-cli 0.174.0 (observed via mailbox/receipt)",
            "omo_admission": "admitted (from workers.yaml readback)",
            "status": "OBSERVED_IN_MAILBOX" if latest_codex_ts else "UNKNOWN",
            "observed_at": latest_codex_ts or cap_obs or "UNKNOWN",
            "source": "genesis-collaboration/mailbox/codex-to-agy + OWNERSHIP.yaml",
            "scope": "WP01–08, WP11, WP14, TASK-3F57B20A, 架构与集成",
        },
        {
            "agent_id": "agy-track-b",
            "role": "Track-B-AGY 独立工程链路负责人（Round 2）",
            "runtime": (
                f"agy {(cap_data.get('agy_runtime') or {}).get('version', 'UNKNOWN')} "
                f"({(cap_data.get('agy_runtime') or {}).get('active_model', 'UNKNOWN')})"
            ),
            "omo_admission": (
                f"{((cap_data.get('omo_registry_readback') or {}).get('agy_entry') or {}).get('admission_state', 'UNKNOWN')} "
                "(OWNERSHIP.yaml track_b.lead=agy; formal OMO Grant pending)"
            ),
            "status": "OBSERVED_IN_CAPABILITY_READBACK" if cap_obs else "UNKNOWN",
            "observed_at": latest_agy_ts or cap_obs or "UNKNOWN",
            "source": "genesis-collaboration/evidence/agy-00-capability-readback-20261206T1826CST.json + OWNERSHIP.yaml",
            "scope": "B2-00..06 (观察台V0.2/指挥中心/接口契约/知识工作台/办公室与实验室/多机)",
            "worktree": "Track-B worktree (branch agy/track-b-world-observatory-v02)",
        },
        {
            "agent_id": "grok-track-b-historical",
            "role": "Track-B 历史先驱（额度暂停，身份与历史成果独立保留）",
            "runtime": "grok 1.0.104 (historical readback)",
            "omo_admission": "declared (enabled=false, track_b_grok_historical)",
            "status": "HISTORICAL_PAUSED",
            "observed_at": cap_obs or "UNKNOWN",
            "source": "genesis-collaboration/OWNERSHIP.yaml",
            "scope": "保留历史邮箱、D-02/03/04/05 评审与 WP13 复核证据，不冒充不继承未签发权限",
        },
        {
            "agent_id": "orca-runtime-mbp-and-mini",
            "role": "共享多 Agent 本地/配对执行资源（MBP local + mini remote）",
            "runtime": f"Orca {(cap_data.get('orca_readback') or {}).get('version', 'UNKNOWN')}",
            "omo_admission": "prior task_9e324f26feeb failed/stopped; native antigravity dispatch tracked separately",
            "status": "OBSERVED_WITH_BOUNDARIES" if orca_obs or cap_obs else "UNKNOWN",
            "observed_at": orca_obs or cap_obs or "UNKNOWN",
            "source": orca_disp["source"],
            "scope": "受控审查会话、隔离 Worktree 与跨机运行时",
        },
    ]

    return {
        "observed_at": now_str,
        "agents_roster": agents_roster,
        "task_registry": task_reg_env,
        "mailbox_reconciliation": make_envelope(
            state=mb_reconcile["state"],
            source="genesis-collaboration/mailbox + round4/collaboration/mailbox",
            data=mb_reconcile,
            observed_at=now_str,
            source_time_utc=now_str,
            freshness="FRESH",
            age_seconds=0,
            freshness_threshold_s=60,
            sha256=mb_reconcile["corpus_sha256"],
            evidence_refs=[
                "genesis-collaboration/mailbox/codex-to-agy/codex-ack-agy-20261206T111804Z.json",
                "genesis-collaboration/mailbox/codex-to-agy/codex-review-result-agy-v01-20261206T112500Z-004.json",
            ],
            note="Live append-only mailbox validation, deduplication, and exact HELLO<->ACK reconciliation",
        ),
        "orca_latest_disposition": orca_disp,
        "physical_nodes_execution": {
            "round1_mini_home_01": mini_receipt,
            "round2_multinode_parallel": multinode_r2,
        },
        "dag": dag_env,
        "agy_capability": cap_env,
    }


def collect_view_d_life(genesis_root: Path) -> dict[str, Any]:
    """View D: Digital Life (O4/O5 pinned sealed history + explicit UNKNOWN current runtime)."""
    life_env = read_json_envelope(
        genesis_root / "round4/evidence/P04-OBS-O4-O5-history.json",
        display_source="round4/evidence/P04-OBS-O4-O5-history.json",
        sealed_historical=True,
        expected_sha256=PINNED_DIGESTS["P04-OBS-O4-O5-history.json"],
    )
    return {
        "observed_at": iso_utc(),
        "live_runtime_status": make_envelope(
            state="UNKNOWN",
            source="round4/evidence/P04-OBS-O4-O5-history.json",
            data={
                "current_state": "UNKNOWN",
                "formal_d0_signed": False,
                "engineering_write_authority_granted_to_digital_life": False,
            },
            freshness="UNKNOWN",
            evidence_refs=["round4/evidence/P04-OBS-O4-O5-history.json"],
            note="No live digital-life autonomous runtime is claimed; engineering authority is strictly separated from digital lives.",
        ),
        "sealed_history": life_env,
    }


def collect_view_e_knowledge(genesis_root: Path, *, enable_live_http: bool = True) -> dict[str, Any]:
    """View E: Knowledge & Wisdom Workbench (delegates to B2-03/04 knowledge_layer)."""
    return build_knowledge_projection(genesis_root, enable_live_http=enable_live_http)


def collect_view_f_value(genesis_root: Path) -> dict[str, Any]:
    """View F: Value, Evolution & Creator Office Brief (pinned sealed digests)."""
    rollup_env = read_json_envelope(
        genesis_root / "round4/evidence/P04-OBS-009-rollup-026.json",
        display_source="round4/evidence/P04-OBS-009-rollup-026.json",
        sealed_historical=True,
        expected_sha256=PINNED_DIGESTS["P04-OBS-009-rollup-026.json"],
    )
    portfolio_env = read_json_envelope(
        genesis_root / "round4/evidence/P04-OBS-008-portfolio.json",
        display_source="round4/evidence/P04-OBS-008-portfolio.json",
        sealed_historical=True,
        expected_sha256=PINNED_DIGESTS["P04-OBS-008-portfolio.json"],
    )
    office_env = read_json_envelope(
        genesis_root / "round4/evidence/P04-OFFICE-001-brief.json",
        display_source="round4/evidence/P04-OFFICE-001-brief.json",
        sealed_historical=True,
        expected_sha256=PINNED_DIGESTS["P04-OFFICE-001-brief.json"],
    )
    decision_brief = build_creator_decision_brief(genesis_root)
    return {
        "observed_at": iso_utc(),
        "resource_rollup_026": rollup_env,
        "portfolio_evidence": portfolio_env,
        "creator_office": office_env,
        "creator_decision_brief": decision_brief,
    }


def collect_full_snapshot(genesis_root: Path, *, enable_live_http: bool = True) -> dict[str, Any]:
    payload = {
        "schema": "world-observatory-v0.2-agy-candidate",
        "observed_at": iso_utc(),
        "read_only": True,
        "views": {
            "A_overview": collect_view_a_overview(genesis_root, enable_live_http=enable_live_http),
            "B_topology": collect_view_b_topology(genesis_root, enable_live_http=enable_live_http),
            "C_command": collect_view_c_command(genesis_root),
            "D_life": collect_view_d_life(genesis_root),
            "E_knowledge": collect_view_e_knowledge(genesis_root, enable_live_http=enable_live_http),
            "F_value": collect_view_f_value(genesis_root),
        },
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    payload["snapshot_sha256"] = hashlib.sha256(raw).hexdigest()
    return payload
