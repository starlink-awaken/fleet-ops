from __future__ import annotations

import json
import math
from pathlib import Path

if __package__:
    from .observation import valid_epoch
else:
    from observation import valid_epoch


_PUBLIC_FIELDS = ("id", "domain", "label", "role", "href", "access", "owner_state")
_ENTRY_FIELDS = set(_PUBLIC_FIELDS) | {"probe_id", "stale_after_s"}
_STATES = ("KNOWN", "UNKNOWN", "STALE", "UNAVAILABLE", "NOT_CONFIGURED")
_OWNER_STATES = ("KNOWN", "UNKNOWN")
_OWNER_BY_ID = {
    "hawkui": "UNKNOWN",
    "grafana-local": "UNKNOWN",
    "prometheus": "UNKNOWN",
    "alertmanager": "UNKNOWN",
    "loki": "UNKNOWN",
    "swiftbar": "UNKNOWN",
    "world-observatory": "UNKNOWN",
    "fleet-hub": "UNKNOWN",
}
_REASONS = (None, "auth_required", "expired", "malformed", "missing", "not_configured", "probe_failed", "timeout")
_PROBE_FIELDS = {"state", "observed_at", "reason"}
_FIXED_ENTRIES = {
    "hawkui": ("HawkUI", "ops-console", "/", "same-origin"),
    "grafana-local": ("Grafana local", "dashboards", "http://127.0.0.1:3300", "loopback"),
    "prometheus": ("Prometheus", "metrics", "http://127.0.0.1:9091", "loopback"),
    "alertmanager": ("Alertmanager", "alerts", "http://genesis-alertmanager.starling-lungfish.ts.net:9093", "tailnet"),
    "loki": ("Loki", "logs", "http://genesis-loki.starling-lungfish.ts.net:3100", "tailnet"),
    "swiftbar": ("SwiftBar", "menu-bar", None, "desktop"),
    "world-observatory": ("Genesis Gap / World Observatory", "project-observatory", "http://world-observatory.starling-lungfish.ts.net", "tailnet"),
    "fleet-hub": ("Fleet Hub", "navigation-portal", "http://fleet-hub.starling-lungfish.ts.net", "tailnet"),
}
_PROBED_ENTRIES = {"hawkui", "grafana-local", "prometheus"}


def _unique_object(pairs: list) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key in catalog")
        result[key] = value
    return result


def load_catalog(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
    if not isinstance(data, dict) or data.keys() != {"schema_version", "entries"}:
        raise ValueError("invalid catalog fields")
    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        raise ValueError("unsupported catalog schema version")
    if not isinstance(data["entries"], list):
        raise ValueError("catalog entries must be a list")

    entries = {}
    for index, entry in enumerate(data["entries"]):
        if not isinstance(entry, dict) or entry.keys() != _ENTRY_FIELDS:
            raise ValueError(f"invalid catalog fields at entry {index}")
        entry_id = entry["id"]
        if not isinstance(entry_id, str) or entry_id not in _FIXED_ENTRIES:
            raise ValueError(f"unknown catalog id at entry {index}")
        if entry_id in entries:
            raise ValueError("duplicate entry id in catalog")
        if tuple(entry[key] for key in ("label", "role", "href", "access")) != _FIXED_ENTRIES[entry_id]:
            raise ValueError(f"invalid catalog label, role, origin, or access at entry {index}")
        domain = "project-governance" if entry_id == "world-observatory" else "fleet-ops"
        if entry["domain"] != domain or entry["owner_state"] not in _OWNER_STATES:
            raise ValueError(f"invalid catalog domain or owner state at entry {index}")
        if entry["owner_state"] != _OWNER_BY_ID[entry_id]:
            raise ValueError(f"invalid catalog owner state at entry {index}")
        probe_id = entry_id if entry_id in _PROBED_ENTRIES else None
        window = entry["stale_after_s"]
        valid_window = window is None if probe_id is None else type(window) is int and window > 0
        if entry["probe_id"] != probe_id or not valid_window:
            raise ValueError(f"invalid catalog probe id or freshness window at entry {index}")
        entries[entry_id] = entry

    if entries.keys() != _FIXED_ENTRIES.keys():
        raise ValueError("catalog is missing required entries")
    return [entries[entry_id] for entry_id in _FIXED_ENTRIES]


def _probe(state: str, observed_at=None, reason=None) -> dict:
    return {"state": state, "observed_at": observed_at, "reason": reason}


def project_catalog(path: Path, probes: dict[str, dict], now: float) -> dict:
    try:
        catalog = load_catalog(path)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return {"schema_version": 1, "state": "ERROR", "reason": "catalog_invalid", "entries": []}
    return {"schema_version": 1, "state": "KNOWN", "reason": None,
            "entries": project_entries(catalog, probes, now)}


def _project_probe(observation: object, now: float, stale_after_s: int) -> dict:
    if observation is None:
        return _probe("UNKNOWN", reason="missing")
    if not isinstance(observation, dict) or observation.keys() - _PROBE_FIELDS:
        return _probe("UNKNOWN", reason="malformed")
    state = observation.get("state")
    observed_at = observation.get("observed_at")
    reason = observation.get("reason")
    if (not isinstance(state, str) or state not in _STATES or reason not in _REASONS
            or (state == "KNOWN" and reason not in (None, "auth_required"))
            or (reason == "auth_required" and state != "KNOWN")):
        return _probe("UNKNOWN", reason="malformed")
    if observed_at is None and state in ("UNKNOWN", "UNAVAILABLE", "NOT_CONFIGURED"):
        return _probe(state, reason=reason)
    if not math.isfinite(now) or not valid_epoch(observed_at, now):
        return _probe("UNKNOWN", reason="malformed")
    if now - observed_at > stale_after_s:
        return _probe("STALE", observed_at, "expired")
    return _probe(state, observed_at, reason)


def project_entries(catalog: list[dict], probes: dict[str, dict], now: float) -> list[dict]:
    """Project a validated catalog and named observations without I/O or mutation."""
    projected = []
    for entry in catalog:
        probe_id = entry["probe_id"]
        probe = _project_probe(probes.get(probe_id), now, entry["stale_after_s"]) if probe_id else _probe("UNKNOWN", reason="not_configured")
        projected.append({**{key: entry[key] for key in _PUBLIC_FIELDS}, "probe": probe})
    return projected
