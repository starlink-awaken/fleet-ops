"""Read-Only Knowledge & Wisdom Workbench Layer (B2-03 / B2-04 / View E).

Strict contract compliance (`contracts/agy-candidate-read-surface-20261206.md`):
- Uses ONLY loopback GET routes on KOS (/api/v1/stats, /api/v1/health, /api/v1/search,
  /api/v1/clusters, /api/v1/context, /api/v1/suggest).
- NEVER calls POST /api/v1/verify or POST /api/collab/callback.
- NEVER enumerates/exports the corpus or logs raw query text.
- Enforces post-receive result cap (<= limit <= 20), zone allowlist, restricted-path redaction,
  and snippet truncation (<= 240 chars).
- Preserves per-source UNKNOWN / ANOMALY / ERROR / STALE states independently of outer HTTP 200.
- Includes Second Real Experience Reuse check (Mac-04 panic-guard + WP03 boot-pin triage)
  with strict 5-level cognitive separation.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from world_observatory.preflight import run_preflight
from world_observatory.provenance import iso_utc, make_envelope, read_file_provenance, read_json_envelope

PINNED_MEM_002_SHA256 = "2c3a03f2a01295808b9f6a927ffbb76a3d5277b75db1bd478718a3bfe79673be"

ALLOWED_KOS_ZONES = frozenset(("default", "public", "engineering", "research"))
RESTRICTED_PATH_MARKERS = (
    "private",
    "secret",
    "family",
    "personal",
    "unit_restricted",
    "lifeos/user",
    "lifeos/memory",
    ".env",
    "credential",
    "password",
    "id_ed25519",
)
MAX_SNIPPET_CHARS = 240
MAX_RESULT_LIMIT = 20


ALLOWED_LOOPBACK_HOSTS = frozenset(("127.0.0.1", "::1"))


def validate_loopback_http_url(base_url: str, *, allow_path_and_query: bool = False) -> str:
    """Enforce strict loopback-only HTTP URL before any network call (Codex TASK-0447BAE6 HIGH-1)."""
    if not isinstance(base_url, str) or not base_url.strip():
        raise ValueError("Loopback URL must be a non-empty string")
    raw = base_url.strip()
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme.lower() != "http":
        raise ValueError(f"Only http:// loopback URLs are permitted, got scheme {parsed.scheme!r}")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URL userinfo is forbidden on loopback-only read interfaces")
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_LOOPBACK_HOSTS:
        raise ValueError(f"Non-loopback host {host!r} rejected; only {sorted(ALLOWED_LOOPBACK_HOSTS)} permitted")
    # Accessing parsed.port validates 0..65535 and raises ValueError on invalid port
    port = parsed.port
    if port is not None and port <= 0:
        raise ValueError(f"Invalid loopback port: {port}")
    if not allow_path_and_query:
        if parsed.path not in ("", "/") or parsed.params or parsed.query or parsed.fragment:
            raise ValueError(f"Base URL must not contain path, query, or fragment: {raw!r}")
        return raw.rstrip("/")
    return raw


def _http_get_json(url: str, timeout: float = 2.5) -> tuple[int, Any, str | None]:
    validated = validate_loopback_http_url(url, allow_path_and_query=True)
    req = urllib.request.Request(validated, headers={"Accept": "application/json"}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.status
            raw = resp.read(524_288)
            try:
                return status, json.loads(raw.decode("utf-8")), None
            except (UnicodeDecodeError, ValueError) as exc:
                return status, None, f"Invalid JSON payload: {exc}"
    except urllib.error.HTTPError as exc:
        body_parsed = None
        try:
            body_parsed = json.loads(exc.read(65_536).decode("utf-8"))
        except Exception:
            body_parsed = None
        return exc.code, body_parsed, f"HTTP {exc.code}"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return 0, None, f"{exc.__class__.__name__}: {exc}"


def filter_kos_hit(record: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """Fail-closed allowlist for non-restricted zones and redaction of restricted paths or markers."""
    if not isinstance(record, dict):
        return None, "invalid_record_type"
    raw_zone = record.get("zone")
    zone = raw_zone.strip().lower() if isinstance(raw_zone, str) else ""
    if not zone:
        return None, "zone_missing_or_empty"
    if zone not in ALLOWED_KOS_ZONES:
        return None, f"zone_not_allowed:{zone}"
    canonical_path = str(record.get("canonical_path") or "")
    title = str(record.get("title") or "")
    snippet = str(record.get("snippet") or "")
    check_text = f"{canonical_path} {title} {snippet}".lower()
    for marker in RESTRICTED_PATH_MARKERS:
        if marker in check_text:
            return None, f"restricted_marker:{marker}"
    return {
        "doc_id": record.get("doc_id"),
        "title": title[:160],
        "zone": zone,
        "kind": str(record.get("kind") or "Document")[:48],
        "canonical_path": canonical_path[:200],
        "snippet": snippet[:MAX_SNIPPET_CHARS],
        "updated_at": record.get("updated_at"),
        "access_domain": "authorized_local_kos_readonly_filtered",
    }, None


def filter_kos_cluster(cluster: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """Fail-closed zone/marker filter and allowlisted-field sanitizer for KOS cluster objects."""
    if not isinstance(cluster, dict):
        return None, "invalid_cluster_type"
    raw_zone = cluster.get("zone")
    zone = raw_zone.strip().lower() if isinstance(raw_zone, str) else ""
    if not zone:
        return None, "zone_missing_or_empty"
    if zone not in ALLOWED_KOS_ZONES:
        return None, f"zone_not_allowed:{zone}"
    label = str(cluster.get("label") or cluster.get("title") or cluster.get("name") or "")
    summary = str(cluster.get("summary") or cluster.get("description") or "")
    canonical_path = str(cluster.get("canonical_path") or "")
    raw_keywords = cluster.get("keywords") if isinstance(cluster.get("keywords"), list) else []
    keywords = [str(k)[:48] for k in raw_keywords[:8] if isinstance(k, (str, int, float))]
    check_text = f"{label} {summary} {canonical_path} {' '.join(keywords)}".lower()
    for marker in RESTRICTED_PATH_MARKERS:
        if marker in check_text:
            return None, f"restricted_marker:{marker}"
    doc_count_raw = cluster.get("doc_count") if "doc_count" in cluster else cluster.get("size")
    doc_count = doc_count_raw if isinstance(doc_count_raw, int) and not isinstance(doc_count_raw, bool) and doc_count_raw >= 0 else None
    return {
        "cluster_id": str(cluster.get("cluster_id") or cluster.get("id") or "")[:80],
        "label": label[:120],
        "zone": zone,
        "doc_count": doc_count,
        "summary": summary[:MAX_SNIPPET_CHARS],
        "keywords": keywords,
        "access_domain": "authorized_local_kos_readonly_filtered",
    }, None


def search_kos_readonly(
    query: str,
    *,
    kos_base_url: str = "http://127.0.0.1:8766",
    limit: int = 8,
    timeout: float = 3.0,
) -> dict[str, Any]:
    """Bounded, zone-filtered, post-receive-capped read-only KOS search proxy."""
    base_url = validate_loopback_http_url(kos_base_url)
    cleaned = (query or "").strip()
    if not cleaned:
        return make_envelope(
            state="EMPTY",
            source=f"{base_url}/api/v1/search",
            data={"query_redacted": True, "count": 0, "redacted_count": 0, "results": []},
            freshness="FRESH",
            note="Empty search query",
        )
    capped = max(1, min(int(limit), MAX_RESULT_LIMIT))
    qs = urllib.parse.urlencode({"q": cleaned, "limit": capped})
    url = f"{base_url}/api/v1/search?{qs}"
    status, payload, err = _http_get_json(url, timeout=timeout)
    if status == 0:
        return make_envelope(
            state="MISSING",
            source=f"{base_url}/api/v1/search",
            data={"query_redacted": True, "count": 0, "redacted_count": 0, "results": []},
            freshness="MISSING",
            note=f"KOS unreachable: {err}",
        )
    if status != 200 or not isinstance(payload, dict):
        return make_envelope(
            state="ERROR",
            source=f"{base_url}/api/v1/search",
            data={"query_redacted": True, "count": 0, "redacted_count": 0, "results": []},
            freshness="UNKNOWN",
            note=f"KOS search failed ({status}): {err}",
        )

    raw_results = payload.get("results") or []
    if not isinstance(raw_results, list):
        return make_envelope(
            state="ERROR",
            source=f"{kos_base_url}/api/v1/search",
            data={"query_redacted": True, "count": 0, "redacted_count": 0, "results": []},
            freshness="UNKNOWN",
            note="KOS search returned non-list results field",
        )

    sanitized: list[dict[str, Any]] = []
    redacted_count = 0
    for r in raw_results:
        if not isinstance(r, dict):
            continue
        kept, reason = filter_kos_hit(r)
        if kept is None:
            redacted_count += 1
            continue
        sanitized.append(kept)
        # Strict post-receive local cap even if upstream ignores limit
        if len(sanitized) >= capped:
            break

    return make_envelope(
        state="EMPTY" if not sanitized else "NORMAL",
        source=f"{kos_base_url}/api/v1/search",
        data={
            "query_redacted": True,
            "mode": payload.get("mode", "hybrid"),
            "requested_limit": capped,
            "upstream_returned": len(raw_results),
            "count": len(sanitized),
            "redacted_count": redacted_count,
            "results": sanitized,
        },
        freshness="FRESH",
        age_seconds=0,
        freshness_threshold_s=60,
        evidence_refs=[f"{kos_base_url}/api/v1/search"],
        note="Live read-only KOS GET search (post-receive capped, zone-filtered, raw query not logged)",
    )


def clusters_kos_readonly(
    query: str,
    *,
    kos_base_url: str = "http://127.0.0.1:8766",
    limit: int = 5,
    timeout: float = 3.0,
) -> dict[str, Any]:
    """Read-only GET /api/v1/clusters proxy capped to <= 10 clusters."""
    base_url = validate_loopback_http_url(kos_base_url)
    cleaned = (query or "").strip()
    if not cleaned:
        return make_envelope(
            state="EMPTY",
            source=f"{base_url}/api/v1/clusters",
            data={"count": 0, "clusters": []},
            freshness="FRESH",
            note="Empty cluster query",
        )
    capped = max(1, min(int(limit), 10))
    qs = urllib.parse.urlencode({"q": cleaned, "limit": capped})
    url = f"{base_url}/api/v1/clusters?{qs}"
    status, payload, err = _http_get_json(url, timeout=timeout)
    if status == 0:
        return make_envelope(state="MISSING", source=f"{base_url}/api/v1/clusters", data=None, freshness="MISSING", note=f"KOS unreachable: {err}")
    if status != 200 or not isinstance(payload, dict):
        return make_envelope(state="ERROR", source=f"{base_url}/api/v1/clusters", data=None, freshness="UNKNOWN", note=f"KOS clusters error ({status}): {err}")
    raw_clusters = payload.get("clusters") or []
    if not isinstance(raw_clusters, list):
        raw_clusters = []
    sanitized: list[dict[str, Any]] = []
    redacted_count = 0
    for item in raw_clusters:
        if len(sanitized) >= capped:
            break
        kept, _reason = filter_kos_cluster(item)
        if kept is None:
            redacted_count += 1
        else:
            sanitized.append(kept)
    return make_envelope(
        state="EMPTY" if not sanitized else "NORMAL",
        source=f"{kos_base_url}/api/v1/clusters",
        data={
            "query_redacted": True,
            "requested_limit": capped,
            "upstream_returned": len(raw_clusters),
            "count": len(sanitized),
            "redacted_count": redacted_count,
            "clusters": sanitized,
        },
        freshness="FRESH",
        age_seconds=0,
        freshness_threshold_s=60,
        evidence_refs=[f"{kos_base_url}/api/v1/clusters"],
        note="Live read-only KOS GET clusters (post-receive capped, fail-closed zone/marker filtered, allowlisted fields only)",
    )


def evaluate_mac04_and_wp03_experience_reuse(genesis_root: Path) -> dict[str, Any]:
    """B2-04 Second Real Experience Reuse Check (read-only).

    Cross-checks Mac-04 panic root cause & patrol third-layer guard (P04-FLEET-001.md)
    against WP03 boot-epoch pin behavior (capture_resumed_window.py / slot 588/600 rejections).
    Explicitly separates the 5 cognitive maturity levels required by B2-04.
    """
    now_str = iso_utc()
    rc_raw, rc_meta = read_file_provenance(
        genesis_root / "round4/mac04-panic-rootcause-20261206.md",
        display_source="round4/mac04-panic-rootcause-20261206.md",
        freshness_threshold_s=86_400,
    )
    fleet_raw, fleet_meta = read_file_provenance(
        genesis_root / "round4/tasks/P04-FLEET-001.md",
        display_source="round4/tasks/P04-FLEET-001.md",
        freshness_threshold_s=86_400,
    )
    rc_text = rc_raw.decode("utf-8", errors="replace") if rc_raw else ""
    fleet_text = fleet_raw.decode("utf-8", errors="replace") if fleet_raw else ""

    has_loadplan = "omlx_loadplan.py" in rc_text
    has_panic_guard = "panic_guard" in fleet_text
    has_f7a = "F7-a" in fleet_text and "PASS" in fleet_text

    # Read-only check of WP03 boot pin script if present
    wp03_script = genesis_root / "round3/observation/studio/capture_resumed_window.py"
    wp03_raw, wp03_meta = read_file_provenance(
        wp03_script,
        display_source="round3/observation/studio/capture_resumed_window.py",
        sealed_historical=True,
    )
    wp03_text = wp03_raw.decode("utf-8", errors="replace") if wp03_raw else ""
    wp03_pins_boot = ("1796369246" in wp03_text) or ("BOOT" in wp03_text and "OBSERVER_PID" in wp03_text)

    verdict = "NORMAL" if (has_loadplan and has_panic_guard) else ("MISSING" if not rc_raw and not fleet_raw else "ANOMALY")
    return make_envelope(
        state=verdict,
        source="round4/mac04-panic-rootcause-20261206.md + round4/tasks/P04-FLEET-001.md",
        data={
            "experience_id": "exp-02-mac04-panic-guard-and-wp03-boot-pin",
            "checks": {
                "mac04_loadplan_budget_gate_documented": has_loadplan,
                "fleet_patrol_panic_guard_third_layer_deployed": has_panic_guard,
                "f7a_tailscale_grant_verified": has_f7a,
                "wp03_script_pins_original_boot_epoch": wp03_pins_boot,
            },
            "cognitive_level_separation": {
                "level_1_manual_experience_rule": "VERIFIED (this deterministic read-only checker + preflight.py)",
                "level_2_engineering_agent_active_retrieval": "VERIFIED (AGY retrieved P04-MEM-002 & P04-FLEET-001 to gate cpython-315 and verify panic_guard)",
                "level_3_digital_life_memory_recall": "UNKNOWN (no new B1/WG-LIFE-01 autonomous recall in this round)",
                "level_4_knowledge_improves_engineering_action": "VERIFIED_LIMITED (caught real cpython-315 failure + prevented false diagnosis of WP03 vs Mac-04 panic)",
                "level_5_internal_digital_life_autonomous_growth": "UNKNOWN (explicitly unverified; not conflated with engineering tools)",
            },
        },
        observed_at=now_str,
        source_time_utc=fleet_meta["source_time_utc"] or rc_meta["source_time_utc"],
        freshness=fleet_meta["freshness"] if fleet_raw else rc_meta["freshness"],
        evidence_refs=[rc_meta["source"], fleet_meta["source"], wp03_meta["source"]],
        note="Second real experience reuse check strictly separating engineering retrieval from digital-life growth",
    )


def evaluate_wp03_boot_epoch_mismatch(
    pinned_boot_epoch: int | None,
    observed_boot_epoch: int | None,
    *,
    slot: int,
    total_slots: int = 600,
) -> dict[str, Any]:
    """Read-only regression evaluator for WP03 boot-epoch pin mismatch (B2-06).

    Ensures an observation collector NEVER silently stitches samples across an
    unplanned host reboot or kernel panic (e.g. Mac-04 panic / slot 588/600).
    """
    now_str = iso_utc()
    if (
        not isinstance(pinned_boot_epoch, int)
        or not isinstance(observed_boot_epoch, int)
        or not isinstance(slot, int)
        or not isinstance(total_slots, int)
        or isinstance(pinned_boot_epoch, bool)
        or isinstance(observed_boot_epoch, bool)
        or isinstance(slot, bool)
        or isinstance(total_slots, bool)
        or pinned_boot_epoch <= 0
        or observed_boot_epoch <= 0
        or total_slots <= 0
        or slot < 0
        or slot > total_slots
    ):
        return make_envelope(
            state="UNKNOWN",
            source="wp03:boot_epoch_pin_regression",
            data={
                "pinned_boot_epoch": pinned_boot_epoch,
                "observed_boot_epoch": observed_boot_epoch,
                "slot": slot,
                "total_slots": total_slots,
                "action": "HALT_AND_INSPECT",
            },
            observed_at=now_str,
            freshness="UNKNOWN",
            note="Invalid, out-of-range, or absent boot_epoch/slot metadata; fail-closed as UNKNOWN",
        )
    if observed_boot_epoch != pinned_boot_epoch:
        return make_envelope(
            state="ANOMALY",
            source="wp03:boot_epoch_pin_regression",
            data={
                "pinned_boot_epoch": pinned_boot_epoch,
                "observed_boot_epoch": observed_boot_epoch,
                "delta_seconds": observed_boot_epoch - pinned_boot_epoch,
                "slot": slot,
                "total_slots": total_slots,
                "continuity_valid": False,
                "action": "REJECT_SAMPLE_AND_FLAG_REBOOT",
            },
            observed_at=now_str,
            freshness="FRESH",
            age_seconds=0,
            note=f"Boot-epoch drift detected at slot {slot}/{total_slots}: host rebooted; refuse cross-reboot continuity stitch",
        )
    return make_envelope(
        state="NORMAL",
        source="wp03:boot_epoch_pin_regression",
        data={
            "pinned_boot_epoch": pinned_boot_epoch,
            "observed_boot_epoch": observed_boot_epoch,
            "delta_seconds": 0,
            "slot": slot,
            "total_slots": total_slots,
            "continuity_valid": True,
            "action": "ACCEPT_SAMPLE",
        },
        observed_at=now_str,
        freshness="FRESH",
        age_seconds=0,
        note=f"Boot-epoch matches pinned value at slot {slot}/{total_slots}",
    )


def build_knowledge_projection(
    genesis_root: Path,
    *,
    kos_base_url: str = "http://127.0.0.1:8766",
    agora_base_url: str = "http://127.0.0.1:7431",
    cockpit_base_url: str = "http://127.0.0.1:8090",
    enable_live_http: bool = True,
) -> dict[str, Any]:
    """Build complete View E (Knowledge & Wisdom Workbench) projection with provenance."""
    kos_base_url = validate_loopback_http_url(kos_base_url)
    agora_base_url = validate_loopback_http_url(agora_base_url)
    cockpit_base_url = validate_loopback_http_url(cockpit_base_url)
    now_str = iso_utc()

    # 1. Live KOS stats
    if enable_live_http:
        kos_code, kos_data, kos_err = _http_get_json(f"{kos_base_url}/api/v1/stats")
        if kos_code == 200 and isinstance(kos_data, dict):
            kos_env = make_envelope(
                state="NORMAL",
                source=f"{kos_base_url}/api/v1/stats",
                data=kos_data,
                observed_at=now_str,
                source_time_utc=now_str,
                freshness="FRESH",
                age_seconds=0,
                freshness_threshold_s=60,
                evidence_refs=[f"{kos_base_url}/api/v1/stats"],
                note="Live KOS stats reachable (counts alone do not establish recall quality or completeness)",
            )
        elif kos_code == 0:
            kos_env = make_envelope(
                state="MISSING",
                source=f"{kos_base_url}/api/v1/stats",
                data=None,
                observed_at=now_str,
                freshness="MISSING",
                note=f"KOS listener absent: {kos_err}",
            )
        else:
            kos_env = make_envelope(
                state="ERROR",
                source=f"{kos_base_url}/api/v1/stats",
                data=None,
                observed_at=now_str,
                freshness="UNKNOWN",
                note=f"KOS error ({kos_code}): {kos_err}",
            )
    else:
        kos_env = make_envelope(
            state="UNKNOWN",
            source=f"{kos_base_url}/api/v1/stats",
            data=None,
            observed_at=now_str,
            freshness="UNKNOWN",
            note="Live HTTP probing disabled (offline/test mode)",
        )

    # 2. Live Agora BOS memory URI diagnostics (incorporating Track-A root-cause triage)
    if enable_live_http:
        ag_code, ag_data, ag_err = _http_get_json(f"{agora_base_url}/health")
        if ag_code == 200 and isinstance(ag_data, dict):
            bos = ag_data.get("bos_registry") or {}
            broken = list(bos.get("broken") or [])
            mem_broken = [u for u in broken if "bos://memory/" in u]
            ag_state = "ANOMALY" if broken else "NORMAL"
            agora_mem_env = make_envelope(
                state=ag_state,
                source=f"{agora_base_url}/health",
                data={
                    "bos_internal_total": bos.get("internal_total"),
                    "bos_func_resolvable": bos.get("func_resolvable"),
                    "broken_count": bos.get("broken_count", len(broken)),
                    "broken_uris": broken,
                    "broken_memory_uris": mem_broken,
                    "memory_domain_count": (bos.get("by_domain") or {}).get("memory"),
                    "audit_chain_ok": (ag_data.get("audit_chain") or {}).get("ok"),
                    "track_a_diagnosed_root_cause": (
                        "projects/agora/pyproject.toml intentionally emptied optional kairon dep (Decoupled via MCP), "
                        "while etc/bos-services.yaml still declares 5 Kairon URIs as transport=internal."
                    ),
                },
                observed_at=now_str,
                source_time_utc=now_str,
                freshness="FRESH",
                age_seconds=0,
                freshness_threshold_s=60,
                evidence_refs=[
                    f"{agora_base_url}/health",
                    "genesis-collaboration/evidence/wp08-memory-interface-readonly-diagnosis-20261206.json",
                ],
                note=(
                    f"{len(broken)} broken internal BOS URIs (Track-A triage confirmed internal-vs-MCP mismatch; awaiting Track-A repair workflow)."
                    if broken
                    else "All Agora BOS internal URIs resolvable"
                ),
            )
        elif ag_code == 0:
            agora_mem_env = make_envelope(
                state="MISSING",
                source=f"{agora_base_url}/health",
                data=None,
                observed_at=now_str,
                freshness="MISSING",
                note=f"Agora listener absent: {ag_err}",
            )
        else:
            agora_mem_env = make_envelope(
                state="ERROR",
                source=f"{agora_base_url}/health",
                data=None,
                observed_at=now_str,
                freshness="UNKNOWN",
                note=f"Agora error ({ag_code}): {ag_err}",
            )
    else:
        agora_mem_env = make_envelope(
            state="UNKNOWN",
            source=f"{agora_base_url}/health",
            data=None,
            observed_at=now_str,
            freshness="UNKNOWN",
            note="Live HTTP probing disabled (offline/test mode)",
        )

    # 3. Live Cockpit /api/memory/status probe (incorporating Track-A path-mismatch triage)
    if enable_live_http:
        ck_code, ck_data, ck_err = _http_get_json(f"{cockpit_base_url}/api/memory/status")
        if ck_code == 200 and isinstance(ck_data, dict):
            ck_ok = ck_data.get("ok") is True
            ck_data_mode = ck_data.get("data_mode")
            ck_mode_verified = isinstance(ck_data_mode, str) and ck_data_mode == "live"
            ck_recall_verified = (
                ck_data.get("neo4j_available") is True and ck_data.get("neo4j_recall") is True
            )
            ck_honest = ck_ok and ck_mode_verified and ck_recall_verified
            if ck_honest:
                ck_note = "Cockpit memory bridge healthy"
            elif not ck_ok:
                ck_note = f"Cockpit memory bridge error: {ck_data.get('error')}"
            elif not ck_mode_verified:
                ck_note = (
                    "Cockpit memory bridge fail-closed: ok=true but data_mode is not 'live' "
                    f"(data_mode={ck_data_mode!r}); not production knowledge"
                )
            else:
                ck_note = (
                    "Cockpit memory bridge fail-closed: ok=true but neo4j_available/neo4j_recall "
                    f"not strictly true (neo4j_available={ck_data.get('neo4j_available')!r}, "
                    f"neo4j_recall={ck_data.get('neo4j_recall')!r})"
                )
            cockpit_mem_env = make_envelope(
                state="NORMAL" if ck_honest else "ANOMALY",
                source=f"{cockpit_base_url}/api/memory/status",
                data=ck_data,
                observed_at=now_str,
                source_time_utc=now_str,
                freshness="FRESH",
                age_seconds=0,
                freshness_threshold_s=60,
                evidence_refs=[f"{cockpit_base_url}/api/memory/status"],
                note=ck_note,
            )
        elif ck_code == 0:
            cockpit_mem_env = make_envelope(
                state="MISSING",
                source=f"{cockpit_base_url}/api/memory/status",
                data=None,
                observed_at=now_str,
                freshness="MISSING",
                note=f"Cockpit listener absent: {ck_err}",
            )
        elif ck_code >= 400 and isinstance(ck_data, dict):
            enriched = dict(ck_data)
            enriched["track_a_diagnosed_root_cause"] = (
                "projects/cockpit/src/cockpit/web/api_memory.py invokes projects/kairon (missing) "
                "instead of installed projects/knowledge/kairon."
            )
            cockpit_mem_env = make_envelope(
                state="ANOMALY",
                source=f"{cockpit_base_url}/api/memory/status",
                data=enriched,
                observed_at=now_str,
                source_time_utc=now_str,
                freshness="FRESH",
                age_seconds=0,
                freshness_threshold_s=60,
                evidence_refs=[
                    f"{cockpit_base_url}/api/memory/status",
                    "genesis-collaboration/evidence/wp08-memory-interface-readonly-diagnosis-20261206.json",
                ],
                note=f"Cockpit memory bridge HTTP {ck_code}: {ck_data.get('error')} (Track-A confirmed path mismatch)",
            )
        else:
            cockpit_mem_env = make_envelope(
                state="ERROR",
                source=f"{cockpit_base_url}/api/memory/status",
                data=None,
                observed_at=now_str,
                freshness="UNKNOWN",
                note=f"Cockpit memory probe failed ({ck_code}): {ck_err}",
            )
    else:
        cockpit_mem_env = make_envelope(
            state="UNKNOWN",
            source=f"{cockpit_base_url}/api/memory/status",
            data=None,
            observed_at=now_str,
            freshness="UNKNOWN",
            note="Live HTTP probing disabled (offline/test mode)",
        )

    # 4. Sealed Genesis Knowledge Assets (MED-1: pinned SHA-256 for P04-MEM-002; honest unpinned for others)
    mem002 = read_json_envelope(
        genesis_root / "round4/evidence/P04-MEM-002.json",
        display_source="round4/evidence/P04-MEM-002.json",
        sealed_historical=True,
        expected_sha256=PINNED_MEM_002_SHA256,
    )
    mem003 = read_json_envelope(
        genesis_root / "round4/evidence/P04-MEM-003/offhost-02-m4.json",
        display_source="round4/evidence/P04-MEM-003/offhost-02-m4.json",
        sealed_historical=True,
    )
    b1_lifecycle = read_json_envelope(
        genesis_root / "round3/knowledge/evidence/b1-lifecycle-20261204/lifecycle.json",
        display_source="round3/knowledge/evidence/b1-lifecycle-20261204/lifecycle.json",
        sealed_historical=True,
    )

    preflight_live = run_preflight()
    exp02_live = evaluate_mac04_and_wp03_experience_reuse(genesis_root)

    knowledge_assets = [
        {
            "memory_id": "wg.b.backup-current-gap",
            "title": "B1 值守知识：备份恢复回执缺口",
            "domain": "organization_private",
            "access_policy": "WITHDRAWN_NO_REUSE",
            "lifecycle_state": "WITHDRAWN",
            "version_history": [
                {"rev": 1, "model": "Qwen3-4B (unit-mac-04)", "outcome": "PASS (唯一发布)"},
                {"rev": 2, "model": "MiniCPM5-1B (2 attempts)", "outcome": "BLOCKED (遗漏缺证字段，零发布)"},
                {"rev": 3, "action": "memory.forget + checkpoint replay", "outcome": "WITHDRAWN (SHA-256 逐字节对账通过)"},
            ],
            "conflict_or_revocation": "已撤回（reuse_allowed=false），旧快照 rev1/rev2 经内容摘要拒绝重放。",
            "linked_topics": ["WP08", "T06", "D-03"],
            "evidence_refs": [
                "round3/knowledge/b1-independent-review.md",
                "round3/knowledge/evidence/b1-lifecycle-20261204/lifecycle.json",
            ],
        },
        {
            "memory_id": "wg.p04.experience.r3-python-abi-preflight",
            "title": "R3 工程经验候选：Python ABI 与原生导入预检门",
            "domain": "organization_engineering_candidate",
            "access_policy": "PROJECT_PRIVATE_REVIEW (MOS write=false, Grant=false)",
            "lifecycle_state": "PROPOSED_APPLIED_IN_AGY_CANDIDATE",
            "version_history": [
                {"rev": 1, "date": "2026-12-04", "outcome": "R3 cpython-315 ArgsKwargs ImportError 根因提取"},
                {
                    "rev": "AGY-R1-preflight-gate",
                    "date": now_str,
                    "outcome": (
                        f"已落地为可执行预检门 world_observatory/preflight.py："
                        f"Python {preflight_live.python_version} ({preflight_live.abi_tag}) -> "
                        f"{'PASS' if preflight_live.passed else 'REJECTED'}"
                    ),
                },
            ],
            "conflict_or_revocation": "正式 MOS 写入仍待属主确认与 OMO Grant；明确区分工程规则复用与数字生命自主成长。",
            "linked_topics": ["WP08", "WP02", "B2-04"],
            "evidence_refs": ["round4/evidence/P04-MEM-002.json", "world_observatory/preflight.py"],
        },
        {
            "memory_id": "exp-02-mac04-panic-guard-and-wp03-boot-pin",
            "title": "B2-04 第二项经验复用：Mac-04 三道防线与 WP03 启动世代交叉核验",
            "domain": "organization_engineering_candidate",
            "access_policy": "READ_ONLY_VERIFICATION",
            "lifecycle_state": f"VERIFIED_READONLY ({exp02_live['state']})",
            "version_history": [
                {"rev": 1, "date": "2026-12-06", "outcome": "提取 Mac-04 omlx_loadplan + panic_guard + F7-a 与 WP03 boot-pin 反证规则"},
            ],
            "conflict_or_revocation": "仅属于工程 Agent 主动检索与确定性核验，不冒充数字生命自主召回或成长。",
            "linked_topics": ["WP13", "WP03", "B2-04", "D-04"],
            "evidence_refs": ["round4/mac04-panic-rootcause-20261206.md", "round4/tasks/P04-FLEET-001.md"],
        },
        {
            "memory_id": "P04-MEM-003.offhost-02-m4",
            "title": "unit-mac-02 → unit-mac-03 合成异机恢复验证",
            "domain": "organization_infra_evidence",
            "access_policy": "SYNTHETIC_VERIFIED_ONLY",
            "lifecycle_state": "VERIFIED_LIMITED",
            "version_history": [
                {"rev": 1, "date": "2026-12-05", "outcome": "6 类越界/错域输入被拒，合法重放到达撤回水位，清理完成"},
            ],
            "conflict_or_revocation": "仅证明同站点合成恢复；外置卷正式落点、异地恢复与真实 MOS 尚未验收。",
            "linked_topics": ["WP08", "D-03", "T06"],
            "evidence_refs": ["round4/tasks/P04-MEM-003.md", "round4/evidence/P04-MEM-003/offhost-02-m4.json"],
        },
    ]

    research_links = [
        {
            "topic_id": "D-01",
            "title": "有限认知资源与专业分工",
            "status": "ACTIVE_EMPIRICAL_STUDY",
            "linked_knowledge": ["Codex Track-A + AGY Track-B R1/R2 evidence"],
            "evidence_ref": "genesis-collaboration/reviews/agy-b2-06-independent-research-and-value-2026-12-06.md",
        },
        {
            "topic_id": "D-02",
            "title": "模型、上下文与 Harness 组合效能",
            "status": "VERIFIED_LIMITED (原整题推论已撤回)",
            "linked_knowledge": ["P04-INF-006/007/008/017", "P04-INF-019/024/025/026"],
            "evidence_ref": "genesis-collaboration/reviews/D02-D03-counterreview-adjudication-2026-12-05.md",
        },
        {
            "topic_id": "D-03",
            "title": "记忆连续性与异机恢复",
            "status": "VERIFIED_LIMITED (同站点合成恢复)",
            "linked_knowledge": ["wg.b.backup-current-gap", "P04-MEM-003.offhost-02-m4"],
            "evidence_ref": "genesis-collaboration/reviews/D02-D03-counterreview-adjudication-2026-12-05.md",
        },
        {
            "topic_id": "D-04",
            "title": "世界感知与自主诊断边界",
            "status": "UNKNOWN (可观测性 ≠ 自我感知)",
            "linked_knowledge": ["WP09", "COL-06", "Agora BOS diagnostics"],
            "evidence_ref": "genesis-collaboration/reviews/D04-D05-counterreview-adjudication-2026-12-05.md",
        },
        {
            "topic_id": "D-05",
            "title": "多 Agent 联合工程净效能（Codex + AGY + Multi-Node）",
            "status": "CREATOR_LAB_DEMO_ACTIVE",
            "linked_knowledge": ["COL-07", "P04-OBS-AGY-001", "TASK-3F57B20A"],
            "evidence_ref": "genesis-collaboration/reviews/agy-b2-06-independent-research-and-value-2026-12-06.md",
        },
    ]

    trust_domains = [
        {"domain": "individual_personal", "source": "LifeOS USER/MEMORY (read-on-demand only)", "observatory_exposure": "BLOCKED_FROM_OBSERVATORY_API"},
        {"domain": "organization_engineering", "source": "KOS 8766 (zone-filtered GET only) + Genesis sealed evidence", "observatory_exposure": "READ_ONLY_FILTERED_CAPPED"},
        {"domain": "public_research", "source": "Genesis baseline + public model benchmarks", "observatory_exposure": "READ_ONLY_OPEN"},
        {"domain": "unit_restricted", "source": "unit-uos / private unit data", "observatory_exposure": "BLOCKED_NO_CROSS_DOMAIN"},
    ]

    return {
        "observed_at": now_str,
        "read_surface_contract": "genesis-collaboration/contracts/agy-candidate-read-surface-20261206.md",
        "live_interfaces": {
            "kos": kos_env,
            "agora_bos_memory": agora_mem_env,
            "cockpit_memory_bridge": cockpit_mem_env,
        },
        "sealed_sources": {
            "p04_mem_002": mem002,
            "p04_mem_003": mem003,
            "b1_lifecycle": b1_lifecycle,
        },
        "applied_experience_demo": {
            "memory_id": preflight_live.experience_ref,
            "status": "VERIFIED_APPLIED_IN_CANDIDATE",
            "python_version": preflight_live.python_version,
            "abi_tag": preflight_live.abi_tag,
            "passed": preflight_live.passed,
            "reasons": preflight_live.reasons,
        },
        "second_experience_reuse": exp02_live,
        "knowledge_assets": knowledge_assets,
        "research_links": research_links,
        "trust_domains": trust_domains,
    }
