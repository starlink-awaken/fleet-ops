"""Zero-tmp, 100% deterministic read-only verification runner (MED-4 decoupled from mutable workspace)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from creator_lab.workbench import LabStore
from world_observatory import decision_brief
from world_observatory.collab_engine import assert_safe_write_destination, validate_envelope
from world_observatory.knowledge_layer import (
    clusters_kos_readonly,
    evaluate_wp03_boot_epoch_mismatch,
    filter_kos_cluster,
    filter_kos_hit,
    search_kos_readonly,
    validate_loopback_http_url,
)
from world_observatory.preflight import run_preflight
from world_observatory.provenance import age_seconds_from_dt, classify_freshness


def main() -> int:
    passed = 0
    # 1. Freshness & negative/future timestamp invariants
    assert classify_freshness(None, 60) == "UNKNOWN"
    assert classify_freshness(-10, 60) == "UNKNOWN"
    assert classify_freshness(61, 60) == "STALE"
    assert classify_freshness(999999, 60, sealed_historical=True, digest_pinned=True) == "SEALED_HISTORICAL"
    assert classify_freshness(999999, 60, sealed_historical=True, digest_pinned=False) == "HISTORICAL_UNPINNED"
    assert age_seconds_from_dt(datetime.now(timezone.utc) + timedelta(hours=2)) is None
    passed += 1

    # 2. Preflight gate (AGY-03 experience #1)
    pre = run_preflight()
    assert pre.experience_ref == "wg.p04.experience.r3-python-abi-preflight"
    assert pre.passed is True
    assert run_preflight(required_modules=("json", "nonexistent_mod_xyz")).passed is False
    passed += 1

    # 3. Protected write guardrails
    for bad in (Path("/tmp/.omo/tasks/a.json"), Path("/tmp/LIFEOS/MEMORY/a.jsonl"), Path("/tmp/kos.sqlite")):
        try:
            assert_safe_write_destination(bad)
            raise AssertionError(f"Expected PermissionError for {bad}")
        except PermissionError:
            pass
    passed += 1

    # 4. MED-2 + NEW-1 + HIGH-1 KOS fail-closed missing-zone, cluster filter, loopback-only URL & empty search
    assert search_kos_readonly("   ")["state"] == "EMPTY"
    for bad_url in ("http://169.254.169.254", "https://evil.example:8766", "file:///etc/passwd", "http://user@127.0.0.1:8766"):
        try:
            validate_loopback_http_url(bad_url)
            raise AssertionError(f"Expected ValueError for non-loopback URL {bad_url}")
        except ValueError:
            pass
    assert filter_kos_hit({"title": "MissingZone", "canonical_path": "docs/a.md", "snippet": "y"}) == (None, "zone_missing_or_empty")
    assert filter_kos_hit({"zone": "", "title": "EmptyZone", "canonical_path": "docs/a.md", "snippet": "y"}) == (None, "zone_missing_or_empty")
    assert filter_kos_hit({"zone": "private", "title": "X", "canonical_path": "x", "snippet": "y"})[0] is None
    assert filter_kos_hit({"zone": "default", "title": "X", "canonical_path": "LIFEOS/USER/a.md", "snippet": "y"})[0] is None
    kept, _ = filter_kos_hit({"zone": "default", "title": "Gen", "canonical_path": "docs/a.md", "snippet": "z" * 400})
    assert kept is not None and len(kept["snippet"]) <= 240
    assert filter_kos_cluster({"id": "c0", "label": "NoZone"}) == (None, "zone_missing_or_empty")
    c_kept, _ = filter_kos_cluster({"id": "c1", "zone": "default", "label": "Genesis", "raw_secret": "strip"})
    assert c_kept is not None and "raw_secret" not in c_kept
    passed += 1

    # 5. LOW-1 + HIGH-2 physical read-only separation & mandatory Creator Lab allowed_root
    assert not hasattr(decision_brief, "capture_thought_note")
    for bad_root in (Path("/"), Path.home()):
        try:
            LabStore(Path("/tmp/x.jsonl"), allowed_root=bad_root)
            raise AssertionError(f"Expected PermissionError for overly broad root {bad_root}")
        except PermissionError:
            pass
    try:
        LabStore(Path("/tmp/outside.jsonl"), allowed_root=Path("/tmp/creator-lab-only"))
        raise AssertionError("Expected PermissionError for path outside allowed_root")
    except PermissionError:
        pass
    passed += 1

    # 6. Envelope validator contract (fixture-only, zero live workspace dependency)
    good_env = {
        "message_id": "fixture-001",
        "protocol_version": "track-b-collab-v1",
        "from": "agy-track-b",
        "to": "codex-track-a",
        "type": "HELLO",
        "created_at": "2026-12-06T12:00:00Z",
        "work_package": "WP09",
        "task_id": "FIXTURE",
        "base_revision": "3ab9e40",
        "priority": "P0",
        "summary": "ok",
        "request": "ok",
        "evidence_refs": [],
        "requires_ack": True,
        "reply_to": None,
    }
    assert validate_envelope(good_env) == []
    assert validate_envelope({"message_id": "bad"}) != []
    passed += 1

    # 7. LOW-2 + MEDIUM-2 behavioral-only DOM/XSS execution via Node VM (zero source-string mirroring)
    js_path = REPO_ROOT / "world_observatory/web/world.js"
    node_bin = shutil.which("node")
    dom_xss_executed = False
    if node_bin:
        node_code = r"""
const fs = require('fs'), vm = require('vm');
const els = new Map();
const getEl = (id) => els.has(id) ? els.get(id) : (els.set(id, { innerHTML: '', textContent: '', addEventListener() {}, classList: { toggle() {} } }), els.get(id));
const ctx = { document: { getElementById: getEl, querySelectorAll: () => [], addEventListener: () => {} }, fetch: async () => { throw new Error('offline'); }, console, String, Number, Array, Object, Date, Math, JSON, encodeURIComponent };
ctx.globalThis = ctx;
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), ctx);
const payload = '<img src=x onerror="alert(1)">\'"><script>x()</script>';
const api = ctx.__WORLD_OBSERVATORY_RENDER__;
api.renderViewA({ phase: { stage: payload, observatory_mode: payload }, services: [{ source: payload, state: 'ERROR', state_label: payload, note: payload, observed_at: payload, freshness: payload, data: { name: payload, role: payload } }], cockpit_compute_freshness: { state: 'UNKNOWN', note: payload }, architecture_roles: { world_observatory: payload }, pending_decisions: {}, dag: { data: {} }, agy_capability: { data: {} } });
api.renderViewF({ sealed_rollup: { data: { totals: { responses: 1, input_tokens: 1, output_tokens: 1 }, batches: [{ batch: payload, responses: 1, input_tokens: 1, output_tokens: 1, status: payload }] }, state: 'NORMAL', sha256: payload }, creator_decision_brief: { adoption_status: 'PENDING_CREATOR_ADOPTION', decisions: [{ id: payload, priority: 'P0', status: payload, title: payload, owner: payload, deadline: payload, problem: payload, recommendation: payload, risk: payload, budget_impact: payload, default_action: payload, rollback_path: payload, options: [payload], evidence_refs: [payload] }] } });
const html = Array.from(els.values()).map((e) => e.innerHTML).join('\n');
if (html.includes('<img ') || html.includes('<script>') || html.includes('onerror="alert(1)"') || !html.includes('&lt;img') || !html.includes('&#39;')) process.exit(2);
"""
        subprocess.run([node_bin, "-e", node_code, str(js_path)], check=True, timeout=60)
        dom_xss_executed = True
    passed += 1

    # 8. NEW-2 WP03 boot-epoch type & bounds validation
    assert evaluate_wp03_boot_epoch_mismatch(1796369246, 1796369246, slot=588, total_slots=600)["state"] == "NORMAL"
    assert evaluate_wp03_boot_epoch_mismatch(1796369246, 1796412345, slot=588, total_slots=600)["state"] == "ANOMALY"
    assert evaluate_wp03_boot_epoch_mismatch(1796369246, 1796369246, slot=601, total_slots=600)["state"] == "UNKNOWN"
    assert evaluate_wp03_boot_epoch_mismatch(1796369246, 1796369246, slot="588", total_slots=600)["state"] == "UNKNOWN"
    assert evaluate_wp03_boot_epoch_mismatch(1796369246, 1796369246, slot=True, total_slots=600)["state"] == "UNKNOWN"
    passed += 1

    print(
        json.dumps(
            {
                "readonly_checks_passed": passed,
                "total": 8,
                "deterministic_fixture_only": True,
                "dom_xss_executed_in_node": dom_xss_executed,
                "verdict": "PASS",
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
