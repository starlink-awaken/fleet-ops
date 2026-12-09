"""Deterministic unit, security, contract, and lifecycle tests for World Observatory V0.2 & Creator Lab.

MED-4 fix: 100% self-contained deterministic fixtures — ZERO reliance on mutable live workspace state.
Live workspace acceptance is separated into `tests/live_acceptance_probe.py`.
Covers ALL Codex integration-review findings (HIGH-1, MED-1..4, LOW-1..2) + B2-01/03/04/05.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from creator_lab.workbench import LabStore, VALID_STAGES
from world_observatory import decision_brief
from world_observatory.collab_engine import (
    append_message_exclusive,
    assert_safe_write_destination,
    scan_mailbox_roots,
    validate_envelope,
)
from world_observatory.collectors import (
    _probe_http,
    collect_dag,
    collect_task_registry,
    collect_view_a_overview,
    collect_view_b_topology,
    collect_view_c_command,
    collect_view_d_life,
)
from world_observatory.decision_brief import build_creator_decision_brief, render_brief_markdown
from world_observatory.knowledge_layer import (
    MAX_SNIPPET_CHARS,
    _http_get_json,
    build_knowledge_projection,
    clusters_kos_readonly,
    evaluate_mac04_and_wp03_experience_reuse,
    evaluate_wp03_boot_epoch_mismatch,
    filter_kos_cluster,
    filter_kos_hit,
    search_kos_readonly,
)
from world_observatory.preflight import run_preflight
from world_observatory.provenance import (
    age_seconds_from_dt,
    classify_freshness,
    read_file_provenance,
    read_json_envelope,
)
from world_observatory.server import make_handler
from world_observatory.service_ctl import run_isolated_lifecycle_rehearsal


def _sample_msg(mid: str, msg_type: str, sender: str, recipient: str, reply_to=None, requires_ack=False):
    return {
        "message_id": mid,
        "protocol_version": "track-b-collab-v1",
        "from": sender,
        "to": recipient,
        "type": msg_type,
        "created_at": "2026-12-06T10:30:00Z",
        "work_package": "WP09",
        "task_id": "P04-OBS-AGY-001",
        "base_revision": "fleet-ops@3ab9e40",
        "priority": "P0",
        "summary": "test summary",
        "request": "test request",
        "evidence_refs": ["ref1"],
        "requires_ack": requires_ack,
        "reply_to": reply_to,
    }


# --- 1. HIGH-1 Regression: Compute Freshness UNKNOWN Must NEVER Become NORMAL ---

def test_high1_compute_freshness_unknown_never_becomes_normal(monkeypatch, tmp_path: Path):
    """Codex HIGH-1: HTTP 200 with missing or malformed generated_at MUST yield state=UNKNOWN."""
    def fake_probe_missing(url, timeout=2.0, parse_json=True):
        if url.endswith("/api/compute/status"):
            return 200, {"summary": {"entry_count": 5}}, None
        return 0, None, "offline"

    monkeypatch.setattr("world_observatory.collectors._probe_http", fake_probe_missing)
    res_missing = collect_view_a_overview(tmp_path, enable_live_http=True)
    cs = res_missing["cockpit_compute_freshness"]
    assert cs["state"] == "UNKNOWN"
    assert cs["freshness"] == "UNKNOWN"

    def fake_probe_malformed(url, timeout=2.0, parse_json=True):
        if url.endswith("/api/compute/status"):
            return 200, {"summary": {"generated_at": "not-a-timestamp", "entry_count": 5}}, None
        return 0, None, "offline"

    monkeypatch.setattr("world_observatory.collectors._probe_http", fake_probe_malformed)
    res_bad = collect_view_a_overview(tmp_path, enable_live_http=True)
    assert res_bad["cockpit_compute_freshness"]["state"] == "UNKNOWN"
    assert res_bad["cockpit_compute_freshness"]["freshness"] == "UNKNOWN"


# --- 2. MED-1 Regression: Sealed Digest Pinning Honesty ---

def test_med1_sealed_historical_unpinned_vs_pinned_and_mismatch(tmp_path: Path):
    """Codex MED-1: unpinned historical files must NOT claim 'verified'; pinned mismatch -> ERROR."""
    f = tmp_path / "hist.json"
    f.write_text('{"ok":true}', encoding="utf-8")
    good_sha = hashlib.sha256(f.read_bytes()).hexdigest()

    # Unpinned read
    unpinned = read_json_envelope(f, sealed_historical=True)
    assert unpinned["digest_pinned"] is False
    assert unpinned["freshness"] == "HISTORICAL_UNPINNED"
    assert "verified" not in unpinned["note"].lower()

    # Pinned matching read
    pinned_ok = read_json_envelope(f, sealed_historical=True, expected_sha256=good_sha)
    assert pinned_ok["state"] == "NORMAL"
    assert pinned_ok["digest_pinned"] is True
    assert pinned_ok["freshness"] == "SEALED_HISTORICAL"
    assert "verified" in pinned_ok["note"].lower()

    # Pinned mismatching read through real collector (View D)
    ev_dir = tmp_path / "round4/evidence"
    ev_dir.mkdir(parents=True)
    (ev_dir / "P04-OBS-O4-O5-history.json").write_text('{"tampered":true}', encoding="utf-8")
    view_d = collect_view_d_life(tmp_path)
    assert view_d["sealed_history"]["state"] == "ERROR"
    assert "mismatch" in view_d["sealed_history"]["note"].lower()


# --- 3. MED-2 Regression: KOS Zone Filtering, Redaction & Post-Receive Result Cap ---

def test_med2_kos_search_enforces_post_receive_cap_and_filters_restricted_records():
    """Codex MED-2 + NEW-1: fail-closed on missing zone, filter search & clusters, and strip raw fields."""
    # Fail-closed on missing or empty zone (Codex NEW-1)
    assert filter_kos_hit({"title": "NoZone", "canonical_path": "docs/a.md", "snippet": "abc"}) == (None, "zone_missing_or_empty")
    assert filter_kos_hit({"zone": "   ", "title": "EmptyZone", "canonical_path": "docs/a.md", "snippet": "abc"}) == (None, "zone_missing_or_empty")
    assert filter_kos_cluster({"cluster_id": "c0", "label": "NoZone"}) == (None, "zone_missing_or_empty")
    assert filter_kos_cluster({"cluster_id": "c1", "zone": "default", "label": "Family Private", "summary": "x"})[0] is None

    kept, reason = filter_kos_hit({"zone": "private", "title": "Secret", "canonical_path": "x", "snippet": "abc"})
    assert kept is None and reason and "zone_not_allowed" in reason

    kept2, reason2 = filter_kos_hit({"zone": "default", "title": "My Key", "canonical_path": "LIFEOS/USER/id.md", "snippet": "abc"})
    assert kept2 is None and reason2 and "restricted_marker" in reason2

    # Spin up mock KOS ignoring limit and returning oversized/restricted search hits + raw clusters
    class OversizedKosHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/api/v1/clusters"):
                clusters = [
                    {"id": "bad-nozone", "label": "Unclassified"},
                    {"id": "bad-priv", "zone": "private", "label": "Private Cluster"},
                    {"id": "bad-marker", "zone": "default", "label": "LIFEOS/MEMORY dump", "raw_secret": "leak"},
                    {"id": "ok-c1", "zone": "default", "label": "Genesis", "doc_count": 5, "summary": "s" * 400, "extra_internal_token": "MUST_STRIP"},
                    {"id": "ok-c2", "zone": "engineering", "label": "Fleet", "doc_count": 3, "keywords": ["k1", "k2"]},
                    {"id": "ok-c3", "zone": "public", "label": "Extra", "doc_count": 1},
                ]
                body = json.dumps({"clusters": clusters}).encode("utf-8")
            else:
                items = [
                    {"doc_id": "bad0", "title": "MissingZone", "canonical_path": "docs/z.md", "snippet": "hi"},
                    {"doc_id": "bad1", "zone": "private", "title": "Private", "canonical_path": "p.md", "snippet": "secret"},
                    {"doc_id": "bad2", "zone": "default", "title": "Cred", "canonical_path": "family/notes.md", "snippet": "secret"},
                ] + [
                    {"doc_id": f"ok{i}", "zone": "default", "title": f"Doc {i}", "canonical_path": f"docs/{i}.md", "snippet": "x" * 500}
                    for i in range(8)
                ]
                body = json.dumps({"mode": "hybrid", "results": items}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), OversizedKosHandler)
    port = srv.server_port
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        res = search_kos_readonly("genesis", kos_base_url=f"http://127.0.0.1:{port}", limit=3)
        assert res["state"] == "NORMAL"
        assert res["data"]["count"] == 3  # Post-receive capped even though upstream sent 11
        assert res["data"]["redacted_count"] == 3
        assert res["data"]["query_redacted"] is True
        assert all(len(r["snippet"]) <= MAX_SNIPPET_CHARS for r in res["data"]["results"])

        cres = clusters_kos_readonly("genesis", kos_base_url=f"http://127.0.0.1:{port}", limit=2)
        assert cres["state"] == "NORMAL"
        assert cres["data"]["count"] == 2
        assert cres["data"]["redacted_count"] == 3
        assert cres["data"]["query_redacted"] is True
        for cl in cres["data"]["clusters"]:
            assert "extra_internal_token" not in cl
            assert len(cl["summary"]) <= MAX_SNIPPET_CHARS
            assert cl["access_domain"] == "authorized_local_kos_readonly_filtered"
    finally:
        srv.shutdown()
        srv.server_close()


# --- 4. MED-3 Regression: Valid Non-Mapping YAML DAG Returns ERROR Envelope ---

def test_med3_non_mapping_yaml_dag_returns_error_envelope(tmp_path: Path):
    """Codex MED-3: valid scalar or list YAML must return ERROR envelope, never raise AttributeError."""
    dag_file = tmp_path / "genesis-collaboration/status/work-package-dag.yaml"
    dag_file.parent.mkdir(parents=True)

    dag_file.write_text("- item1\n- item2\n", encoding="utf-8")
    env_list = collect_dag(tmp_path)
    assert env_list["state"] == "ERROR"
    assert "expected mapping" in env_list["note"]

    dag_file.write_text('"just-a-scalar"\n', encoding="utf-8")
    env_scalar = collect_dag(tmp_path)
    assert env_scalar["state"] == "ERROR"


# --- 5. MED-4 Regression: Fixture-Based Mailbox Reconciliation & Fresh-Process Recovery ---

def test_med4_fixture_mailbox_reconciliation_and_fresh_process_recovery(tmp_path: Path):
    """Codex MED-4: unit test uses isolated fixture mailbox, independent of volatile real workspace."""
    mb = tmp_path / "genesis-collaboration/mailbox"
    hello = _sample_msg("agy-hello-fix-001", "HELLO", "agy-track-b", "codex-track-a", requires_ack=True)
    ack = _sample_msg("codex-ack-fix-001", "ACK", "codex-track-a", "agy-track-b", reply_to="agy-hello-fix-001")
    spoof_ack = _sample_msg("grok-ack-spoof", "ACK", "grok", "agy-track-b", reply_to="agy-hello-fix-001")

    assert validate_envelope(hello) == []
    p1 = append_message_exclusive(mb / "agy-to-codex", hello, allowed_root=tmp_path)
    assert p1.exists()
    with pytest.raises(FileExistsError):
        append_message_exclusive(mb / "agy-to-codex", hello, allowed_root=tmp_path)
    append_message_exclusive(mb / "codex-to-agy", ack, allowed_root=tmp_path)
    append_message_exclusive(mb / "grok-to-codex", spoof_ack, allowed_root=tmp_path)

    r1 = scan_mailbox_roots([("genesis-collaboration/mailbox", mb)])
    assert r1["state"] == "NORMAL"
    assert r1["total_messages"] == 3
    assert r1["invalid_messages"] == 0
    assert r1["duplicate_ids"] == {}
    assert r1["handshakes"][0]["verified_unique_ack"] is True
    assert r1["pending_acks"] == []

    # Fresh subprocess recovery on fixture root
    proc = subprocess.run(
        [sys.executable, "-m", "world_observatory.collab_engine", "reconcile", "--genesis-root", str(tmp_path)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    r2 = json.loads(proc.stdout)
    assert r2["corpus_sha256"] == r1["corpus_sha256"]


# --- 6. LOW-1 & LOW-2 Regressions: Physical Read/Write Separation + XSS Escaping ---

def test_low1_world_observatory_has_no_write_thought_capture_and_creator_lab_is_separate(tmp_path: Path):
    """Codex LOW-1: world_observatory.decision_brief is strictly read-only; creator_lab handles opt-in drafts."""
    assert not hasattr(decision_brief, "capture_thought_note")
    brief = build_creator_decision_brief(tmp_path)
    assert brief["read_only"] is True
    assert brief["adoption_status"] == "PENDING_CREATOR_ADOPTION"
    md = render_brief_markdown(brief)
    assert "创造者办公室" in md

    # Creator Lab 8-stage workflow in isolated temp path
    lab = LabStore(tmp_path / "lab/d05.jsonl", allowed_root=tmp_path)
    for st in ("thought", "problem", "hypothesis", "topic", "experiment", "critique", "decision"):
        rec = lab.append_record(topic_id="D-05", stage=st, title=f"Stage {st}", content="Evidence body", author="agy-track-b")
        assert rec["stage"] == st
    dossier = lab.export_dossier_markdown("D-05")
    assert "Creator Lab 研究课题档案 · D-05" in dossier
    assert len(lab.read_topic("D-05")) == 7
    assert len(VALID_STAGES) == 8

    # Creator Lab must still block protected core paths even inside allowed_root
    with pytest.raises(PermissionError):
        LabStore(tmp_path / ".omo/tasks/hack.jsonl", allowed_root=tmp_path)


def test_low2_world_js_escapes_dynamic_values_and_server_blocks_traversal():
    """Codex LOW-2: execute actual world.js renderers in Node with hostile XSS payloads and assert escaped HTML."""
    js_path = REPO_ROOT / "world_observatory/web/world.js"
    node_script = r"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync(process.argv[1], 'utf8');
const els = new Map();
function getEl(id) {
  if (!els.has(id)) {
    els.set(id, { id, innerHTML: '', textContent: '', value: '', addEventListener() {}, classList: { toggle() {}, add() {}, remove() {} } });
  }
  return els.get(id);
}
const ctx = {
  document: {
    getElementById: getEl,
    querySelectorAll: () => [],
    addEventListener: () => {},
  },
  fetch: async () => { throw new Error('no network in unit test'); },
  console,
  String, Number, Array, Object, Date, Math, JSON, encodeURIComponent,
};
ctx.globalThis = ctx;
vm.runInNewContext(code, ctx);
const api = ctx.__WORLD_OBSERVATORY_RENDER__;
const hostile = '<img src=x onerror="alert(1)">\'"><script>evil()</script>';

const escaped = api.esc(hostile);
if (escaped.includes('<img') || escaped.includes('<script') || !escaped.includes('&lt;img') || !escaped.includes('&#39;')) {
  throw new Error('esc() failed on hostile payload: ' + escaped);
}

api.renderViewA({
  phase: { stage: hostile, observatory_mode: hostile },
  services: [{ source: hostile, state: 'ERROR', state_label: hostile, note: hostile, observed_at: hostile, freshness: hostile, data: { name: hostile, role: hostile } }],
  cockpit_compute_freshness: { state: 'UNKNOWN', state_label: hostile, source_time_utc: hostile, note: hostile },
  architecture_roles: { world_observatory: hostile },
  pending_decisions: { decision_count: 1, p0_count: 1 },
  dag: { data: { work_packages: [] } },
  agy_capability: { data: {} },
});

api.renderViewF({
  sealed_rollup: { data: { totals: { responses: 1, input_tokens: 1, output_tokens: 1 }, batches: [{ batch: hostile, responses: 1, input_tokens: 1, output_tokens: 1, status: hostile }] }, state: 'NORMAL', sha256: hostile },
  creator_decision_brief: {
    adoption_status: 'PENDING_CREATOR_ADOPTION',
    decisions: [{
      id: hostile, priority: 'P0', status: hostile, title: hostile, owner: hostile, deadline: hostile,
      problem: hostile, recommendation: hostile, risk: hostile, budget_impact: hostile,
      default_action: hostile, rollback_path: hostile, options: [hostile], evidence_refs: [hostile],
    }],
  },
});

const allHtml = Array.from(els.values()).map((e) => e.innerHTML).join('\n');
for (const forbidden of ['<img ', '<script>', 'onerror="alert(1)"', "'\"><script>"]) {
  if (allHtml.includes(forbidden)) {
    throw new Error('Unescaped hostile XSS payload reached DOM innerHTML: ' + forbidden);
  }
}
if (!allHtml.includes('&lt;img src=x onerror=&quot;alert(1)&quot;&gt;&#39;&quot;&gt;&lt;script&gt;evil()&lt;/script&gt;')) {
  throw new Error('Expected escaped hostile payload to be rendered');
}
console.log(JSON.stringify({ dom_xss_regression_passed: true, rendered_elements: els.size }));
"""
    proc = subprocess.run(["node", "-e", node_script, str(js_path)], capture_output=True, text=True, check=True)
    res = json.loads(proc.stdout)
    assert res["dom_xss_regression_passed"] is True and res["rendered_elements"] >= 4


# --- 7. Provenance, Preflight, Negative Age, Malformed JSON, View B/C & Experience Reuse ---

def test_freshness_negative_age_future_ts_and_file_states(tmp_path: Path):
    assert classify_freshness(None, 60) == "UNKNOWN"
    assert classify_freshness(-5, 60) == "UNKNOWN"
    assert classify_freshness(61, 60) == "STALE"
    assert age_seconds_from_dt(datetime.now(timezone.utc) + timedelta(hours=1)) is None

    assert read_json_envelope(tmp_path / "absent.json")["state"] == "MISSING"
    empty = tmp_path / "empty.json"
    empty.write_text("{}", encoding="utf-8")
    assert read_json_envelope(empty)["state"] == "EMPTY"
    bad = tmp_path / "bad.json"
    bad.write_text("{bad", encoding="utf-8")
    assert read_json_envelope(bad)["state"] == "ERROR"
    link = tmp_path / "link.json"
    link.symlink_to(empty)
    raw, meta = read_file_provenance(link)
    assert raw is None and meta["state"] == "ERROR"


def test_preflight_and_second_experience_reuse(tmp_path: Path):
    ok = run_preflight()
    assert ok.experience_ref == "wg.p04.experience.r3-python-abi-preflight"
    assert ok.passed is True
    assert run_preflight(required_modules=("json", "nonexistent_mod_xyz")).passed is False

    # Second experience reuse on synthetic fixture
    (tmp_path / "round4/tasks").mkdir(parents=True)
    (tmp_path / "round4/mac04-panic-rootcause-20261206.md").write_text("omlx_loadplan.py", encoding="utf-8")
    (tmp_path / "round4/tasks/P04-FLEET-001.md").write_text("panic_guard F7-a PASS", encoding="utf-8")
    exp2 = evaluate_mac04_and_wp03_experience_reuse(tmp_path)
    assert exp2["state"] == "NORMAL"
    assert exp2["data"]["checks"]["mac04_loadplan_budget_gate_documented"] is True
    assert exp2["data"]["checks"]["fleet_patrol_panic_guard_third_layer_deployed"] is True
    assert "UNKNOWN" in exp2["data"]["cognitive_level_separation"]["level_5_internal_digital_life_autonomous_growth"]


def test_malformed_json_http_200_maps_to_error_not_missing():
    class BadJsonHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"{invalid-json"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), BadJsonHandler)
    port = srv.server_port
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        assert _probe_http(f"http://127.0.0.1:{port}/bad")[0] == 200
        assert _http_get_json(f"http://127.0.0.1:{port}/bad")[0] == 200
        assert search_kos_readonly("genesis", kos_base_url=f"http://127.0.0.1:{port}")["state"] == "ERROR"
    finally:
        srv.shutdown()
        srv.server_close()


def test_view_b_and_view_c_epistemic_honesty(monkeypatch, tmp_path: Path):
    def fake_probe(url, timeout=2.0, parse_json=True):
        if url.endswith("/api/overview"):
            return 200, {"stale": False, "age_s": -12, "hosts": {"h1": {"id": "h1", "state": "up"}}}, None
        if url.endswith("/api/service-health"):
            return 200, {"age_s": 10, "services": [{"name": "svc", "status": "down"}]}, None
        return 0, None, "unused"

    monkeypatch.setattr("world_observatory.collectors._probe_http", fake_probe)
    vb = collect_view_b_topology(tmp_path, enable_live_http=True)
    assert vb["fleet_overview"]["state"] == "UNKNOWN"
    assert vb["service_health"]["state"] == "ANOMALY"

    vc = collect_view_c_command(tmp_path)
    for agent in vc["agents_roster"]:
        assert agent["status"] != "ACTIVE"
        assert agent["source"] and agent["observed_at"]


def test_write_guardrails_reject_core_paths(tmp_path: Path):
    for bad in (tmp_path / ".omo/tasks/x.json", tmp_path / "LIFEOS/MEMORY/x.jsonl", tmp_path / "kos.sqlite"):
        with pytest.raises(PermissionError):
            assert_safe_write_destination(bad)


# --- 8. Loopback Server Security + Health Endpoint + B2-01 Managed Service Rehearsal ---

def test_loopback_server_security_health_and_all_routes(tmp_path: Path):
    handler = make_handler(tmp_path, enable_live_http=False)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for route in (
            "/world.html",
            "/api/observatory/health",
            "/api/observatory/summary",
            "/api/observatory/topology",
            "/api/observatory/command",
            "/api/observatory/life",
            "/api/observatory/knowledge",
            "/api/observatory/knowledge/search?q=genesis",
            "/api/observatory/knowledge/clusters?q=genesis",
            "/api/observatory/value",
            "/api/observatory/full",
        ):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", route, headers={"Host": f"127.0.0.1:{port}"})
            resp = conn.getresponse()
            raw = resp.read()
            assert resp.status == 200, f"Route {route} failed with {resp.status}"
            assert resp.getheader("Cache-Control") == "no-store"
            assert resp.getheader("X-Content-Type-Options") == "nosniff"
            if route == "/api/observatory/health":
                hc = json.loads(raw)
                assert hc["read_only"] is True and hc["bind_host"] == "127.0.0.1" and len(hc["code_sha256"]) == 64
            conn.close()

        for method in ("POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request(method, "/api/observatory/summary", headers={"Host": f"127.0.0.1:{port}"})
            resp = conn.getresponse()
            resp.read()
            assert resp.status == 405
            conn.close()

        # Bad Host -> 421, path traversal -> 404
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/observatory/health", headers={"Host": "evil.example:9999"})
        assert conn.getresponse().status == 421
        conn.close()

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/../server.py", headers={"Host": f"127.0.0.1:{port}"})
        assert conn.getresponse().status == 404
        conn.close()
    finally:
        server.shutdown()
        server.server_close()


def test_fcrp_route_returns_error_envelope_for_malformed_receipt(tmp_path: Path):
    """A corrupt FCRP receipt must not terminate the loopback read route."""
    receipt = tmp_path / (
        "genesis-collaboration/evidence/"
        "track-i-federated-config-projection-readback-20261207T0007CST.json"
    )
    receipt.parent.mkdir(parents=True)
    receipt.write_bytes(b"{invalid-json")

    handler = make_handler(tmp_path, enable_live_http=False)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/observatory/fcrp", headers={"Host": f"127.0.0.1:{port}"})
        response = conn.getresponse()
        payload = json.loads(response.read())
        assert response.status == 200
        assert payload["state"] == "ERROR"
        assert payload["freshness"] == "UNKNOWN"
        assert "有效 UTF-8 JSON" in payload["data"]["reason"]
        conn.close()
    finally:
        server.shutdown()
        server.server_close()


def test_b2_01_isolated_managed_service_lifecycle_rehearsal(tmp_path: Path):
    """B2-01: verifies detached start, healthcheck, SIGKILL crash detection, recovery restart, and stop."""
    res = run_isolated_lifecycle_rehearsal(tmp_path)
    assert res["launchagent_installed"] is False
    assert res["all_passed"] is True
    assert len(res["steps"]) == 4


def test_collectors_degrade_gracefully_without_pyyaml(monkeypatch, tmp_path: Path):
    """Pure-stdlib worker nodes (e.g. Debian 13 x86_64 without PyYAML) must degrade to ERROR envelope cleanly."""
    dag_file = tmp_path / "genesis-collaboration/status/work-package-dag.yaml"
    reg_file = tmp_path / "genesis-collaboration/TASK-REGISTRY.yaml"
    dag_file.parent.mkdir(parents=True)
    dag_file.write_text("work_packages: []\n", encoding="utf-8")
    reg_file.write_text("entries: []\n", encoding="utf-8")

    monkeypatch.setattr("world_observatory.collectors.yaml", None)
    d_env = collect_dag(tmp_path)
    r_env = collect_task_registry(tmp_path)
    assert d_env["state"] == "ERROR" and "PyYAML" in d_env["note"]
    assert r_env["state"] == "ERROR" and "PyYAML" in r_env["note"]


def test_wp03_boot_epoch_mismatch_detection():
    """B2-06 + Codex NEW-2 regression: WP03 boot-epoch pin validates types/bounds and rejects reboot drift."""
    ok = evaluate_wp03_boot_epoch_mismatch(1796369246, 1796369246, slot=588, total_slots=600)
    assert ok["state"] == "NORMAL"
    assert ok["data"]["continuity_valid"] is True

    drifted = evaluate_wp03_boot_epoch_mismatch(1796369246, 1796412345, slot=588, total_slots=600)
    assert drifted["state"] == "ANOMALY"
    assert drifted["data"]["continuity_valid"] is False
    assert drifted["data"]["action"] == "REJECT_SAMPLE_AND_FLAG_REBOOT"

    # Codex NEW-2: invalid types, booleans, and out-of-range slots must fail-closed as UNKNOWN without TypeError
    for bad_args in (
        (1796369246, None, 588, 600),
        (1796369246, 1796369246, 601, 600),
        (1796369246, 1796369246, -1, 600),
        (1796369246, 1796369246, "588", 600),
        (1796369246, 1796369246, True, 600),
        (1796369246, 1796369246, 10, "600"),
        (1796369246, 1796369246, 10, 0),
    ):
        bad = evaluate_wp03_boot_epoch_mismatch(bad_args[0], bad_args[1], slot=bad_args[2], total_slots=bad_args[3])
        assert bad["state"] == "UNKNOWN"
        assert bad["data"]["action"] == "HALT_AND_INSPECT"


def test_task0447_high1_non_loopback_kos_url_rejected_before_network(monkeypatch, tmp_path: Path):
    """Codex TASK-0447BAE6 HIGH-1: non-loopback kos_base_url rejected before ANY network call."""
    import urllib.request

    def _forbid_network(*args, **kwargs):
        raise AssertionError("Network must NEVER be invoked for non-loopback URLs!")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid_network)
    lab = LabStore(tmp_path / "lab/d05.jsonl", allowed_root=tmp_path)

    bad_urls = (
        "http://169.254.169.254",
        "https://127.0.0.1:8766",
        "http://evil.example:8766",
        "http://localhost:8766",
        "file:///etc/passwd",
        "http://user:pass@127.0.0.1:8766",
        "http://127.0.0.1:8766/extra",
    )
    for bad in bad_urls:
        with pytest.raises(ValueError):
            search_kos_readonly("genesis", kos_base_url=bad)
        with pytest.raises(ValueError):
            clusters_kos_readonly("genesis", kos_base_url=bad)
        with pytest.raises(ValueError):
            build_knowledge_projection(tmp_path, kos_base_url=bad, enable_live_http=True)
        with pytest.raises(ValueError):
            lab.link_kos_readonly(topic_id="D-05", query="genesis", kos_base_url=bad)


def test_task0447_high2_creator_lab_mandatory_allowed_root_and_cli_rejection(tmp_path: Path):
    """Codex TASK-0447BAE6 HIGH-2: LabStore and CLI require explicit bounded allowed_root and reject outside paths."""
    lab_root = tmp_path / "allowed_lab"
    outside_dir = tmp_path / "outside"
    lab_root.mkdir()
    outside_dir.mkdir()

    # Constructor requires allowed_root and blocks overly broad roots
    with pytest.raises(TypeError):
        LabStore(lab_root / "a.jsonl")  # type: ignore[call-arg]
    with pytest.raises(PermissionError):
        LabStore(lab_root / "a.jsonl", allowed_root=Path("/"))
    with pytest.raises(PermissionError):
        LabStore(lab_root / "a.jsonl", allowed_root=Path.home())

    # CLI without --allowed-root must fail
    p_missing = subprocess.run(
        [sys.executable, "-B", "-m", "creator_lab.workbench", "add", "--store", str(lab_root / "a.jsonl"), "--topic", "T1", "--stage", "thought", "--title", "t", "--content", "c"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    assert p_missing.returncode != 0
    assert not (lab_root / "a.jsonl").exists()

    # CLI with --store outside --allowed-root must fail and NOT create file
    outside_store = outside_dir / "escape.jsonl"
    p_outside = subprocess.run(
        [sys.executable, "-B", "-m", "creator_lab.workbench", "add", "--allowed-root", str(lab_root), "--store", str(outside_store), "--topic", "T1", "--stage", "thought", "--title", "t", "--content", "c"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    assert p_outside.returncode != 0
    assert not outside_store.exists()

    # CLI with protected core path inside --allowed-root must still fail
    core_store = lab_root / ".omo/tasks/hack.jsonl"
    p_core = subprocess.run(
        [sys.executable, "-B", "-m", "creator_lab.workbench", "add", "--allowed-root", str(lab_root), "--store", str(core_store), "--topic", "T1", "--stage", "thought", "--title", "t", "--content", "c"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    assert p_core.returncode != 0
    assert not core_store.exists()

    # Valid CLI add + export inside --allowed-root succeeds; export --out outside root fails
    valid_store = lab_root / "ok.jsonl"
    p_ok = subprocess.run(
        [sys.executable, "-B", "-m", "creator_lab.workbench", "add", "--allowed-root", str(lab_root), "--store", str(valid_store), "--topic", "T1", "--stage", "thought", "--title", "Title", "--content", "Body"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(p_ok.stdout)["stage"] == "thought"

    outside_md = outside_dir / "escape.md"
    p_exp_bad = subprocess.run(
        [sys.executable, "-B", "-m", "creator_lab.workbench", "export", "--allowed-root", str(lab_root), "--store", str(valid_store), "--topic", "T1", "--out", str(outside_md)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    assert p_exp_bad.returncode != 0
    assert not outside_md.exists()

    inside_md = lab_root / "dossier.md"
    subprocess.run(
        [sys.executable, "-B", "-m", "creator_lab.workbench", "export", "--allowed-root", str(lab_root), "--store", str(valid_store), "--topic", "T1", "--out", str(inside_md)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    assert inside_md.exists() and "Title" in inside_md.read_text(encoding="utf-8")


def test_task0447_medium1_launchagent_template_has_no_mutable_worktree_path():
    """Codex TASK-0447BAE6 MEDIUM-1: LaunchAgent template must be non-installable and not point to mutable worktree."""
    import plistlib

    tpl = REPO_ROOT / "world_observatory/launchd/com.worldgenesis.observatory-v02.plist.template"
    raw = tpl.read_bytes()
    parsed = plistlib.loads(raw)
    assert "agy-track-b-round2-v02" not in parsed["WorkingDirectory"]
    assert "UNINSTALLED-PLACEHOLDER" in parsed["WorkingDirectory"]
    assert parsed["XWorldGenesisTemplateStatus"] == "NON_INSTALLABLE_UNTIL_VERSIONED_RELEASE_AND_APPROVAL"
