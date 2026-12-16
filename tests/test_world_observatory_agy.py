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
        timeout=60,
    )
    r2 = json.loads(proc.stdout)
    assert r2["corpus_sha256"] == r1["corpus_sha256"]


def test_mailbox_read_failure_is_reported_and_scan_continues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    mailbox = tmp_path / "genesis-collaboration/mailbox"
    channel = mailbox / "codex-to-agy"
    good = _sample_msg("good-status", "STATUS", "codex-track-a", "agy-track-b")
    unreadable = _sample_msg("transient-read-error", "STATUS", "codex-track-a", "agy-track-b")
    append_message_exclusive(channel, good, allowed_root=tmp_path)
    blocked_path = append_message_exclusive(channel, unreadable, allowed_root=tmp_path)

    original_read_bytes = Path.read_bytes

    def fail_one_mailbox_read(path: Path) -> bytes:
        if path == blocked_path:
            raise OSError(11, "Resource deadlock avoided")
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", fail_one_mailbox_read)
    result = scan_mailbox_roots([("genesis-collaboration/mailbox", mailbox)])

    assert result["state"] == "ANOMALY"
    assert result["mailbox_complete"] is False
    assert result["total_messages"] == 2
    assert result["valid_messages"] == 1
    assert result["invalid_messages"] == 1
    assert result["unreadable_messages"] == 1
    assert result["channel_counts"]["genesis-collaboration/mailbox/codex-to-agy"] == 2
    assert result["unreadable_details"] == [
        {
            "path": "genesis-collaboration/mailbox/codex-to-agy/transient-read-error.json",
            "errno": 11,
        }
    ]
    assert result["invalid_details"][-1] == {
        "path": "genesis-collaboration/mailbox/codex-to-agy/transient-read-error.json",
        "errors": ["Mailbox read failed (errno=11)"],
    }
    assert "body" not in str(result["unreadable_details"])

    command_view = collect_view_c_command(tmp_path)
    mailbox_envelope = command_view["mailbox_reconciliation"]
    assert mailbox_envelope["state"] == "ANOMALY"
    assert mailbox_envelope["data"]["mailbox_complete"] is False
    assert mailbox_envelope["data"]["unreadable_details"] == result["unreadable_details"]



def test_full_observatory_route_survives_mailbox_read_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    mailbox = tmp_path / "genesis-collaboration/mailbox"
    channel = mailbox / "codex-to-agy"
    message = _sample_msg("transient-read-error", "STATUS", "codex-track-a", "agy-track-b")
    blocked_path = append_message_exclusive(channel, message, allowed_root=tmp_path)
    original_read_bytes = Path.read_bytes

    def fail_one_mailbox_read(path: Path) -> bytes:
        if path == blocked_path:
            raise OSError(11, "Resource deadlock avoided")
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", fail_one_mailbox_read)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(tmp_path, enable_live_http=False))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        conn.request(
            "GET",
            "/api/observatory/full",
            headers={"Host": f"127.0.0.1:{server.server_port}"},
        )
        response = conn.getresponse()
        body = response.read()
        assert response.status == 200
        payload = json.loads(body)
        mailbox_envelope = payload["views"]["C_command"]["mailbox_reconciliation"]
        assert mailbox_envelope["state"] == "ANOMALY"
        assert mailbox_envelope["data"]["mailbox_complete"] is False
        assert mailbox_envelope["data"]["unreadable_details"] == [
            {
                "path": "genesis-collaboration/mailbox/codex-to-agy/transient-read-error.json",
                "errno": 11,
            }
        ]
        conn.close()
    finally:
        server.shutdown()
        server.server_close()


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
    proc = subprocess.run(["node", "-e", node_script, str(js_path)], capture_output=True, text=True, check=True, timeout=60)
    res = json.loads(proc.stdout)
    assert res["dom_xss_regression_passed"] is True and res["rendered_elements"] >= 4


def test_cockpit_fixture_is_not_rendered_as_healthy_production_knowledge():
    """A reachable bridge backed only by fixtures must not look production-healthy."""
    js_path = REPO_ROOT / "world_observatory/web/world.js"
    node_script = r"""
const fs = require('fs');
const vm = require('vm');
const els = new Map();
function getEl(id) {
  if (!els.has(id)) els.set(id, { id, innerHTML: '', textContent: '', value: '', addEventListener() {}, classList: { toggle() {}, add() {}, remove() {} } });
  return els.get(id);
}
const ctx = {
  document: { getElementById: getEl, querySelectorAll: () => [], addEventListener: () => {} },
  fetch: async () => { throw new Error('no network in unit test'); },
  console, String, Number, Array, Object, Date, Math, JSON, encodeURIComponent,
};
ctx.globalThis = ctx;
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), ctx);
ctx.__WORLD_OBSERVATORY_RENDER__.renderViewE({ live_interfaces: {
  cockpit_memory_bridge: {
    state: 'NORMAL', state_label: '正常', note: 'Cockpit memory bridge healthy',
    data: { data_mode: 'fixture', neo4j_available: false, neo4j_recall: false, live_backends: [] },
  },
} });
let html = getEl('knowledge-interfaces').innerHTML;
if (html.includes('data-state="NORMAL"') || html.includes('健康') || html.includes('healthy') || !html.includes('仅演示数据') || !html.includes('生产召回未就绪') || !html.includes('接口状态 正常')) {
  throw new Error('fixture-only memory bridge was presented as healthy: ' + html);
}
ctx.__WORLD_OBSERVATORY_RENDER__.renderViewE({ live_interfaces: {
  cockpit_memory_bridge: {
    state: 'NORMAL', state_label: '正常', note: 'Cockpit memory bridge healthy',
    data: { data_mode: 'live', neo4j_available: true, neo4j_recall: true, live_backends: ['neo4j'] },
  },
} });
html = getEl('knowledge-interfaces').innerHTML;
if (!html.includes('data-state="NORMAL"') || !html.includes('健康')) {
  throw new Error('live-backed memory bridge lost its healthy state: ' + html);
}
console.log(JSON.stringify({ fixture_honesty_passed: true }));
"""
    proc = subprocess.run(["node", "-e", node_script, str(js_path)], capture_output=True, text=True, check=True, timeout=60)
    assert json.loads(proc.stdout)["fixture_honesty_passed"] is True


def test_cockpit_mixed_or_backend_degraded_modes_are_not_rendered_as_healthy():
    """mixed 模式（部分后端 fixture）与 live+后端不可用都必须降级，不得渲染为健康。"""
    js_path = REPO_ROOT / "world_observatory/web/world.js"
    node_script = r"""
const fs = require('fs');
const vm = require('vm');
const els = new Map();
function getEl(id) {
  if (!els.has(id)) els.set(id, { id, innerHTML: '', textContent: '', value: '', addEventListener() {}, classList: { toggle() {}, add() {}, remove() {} } });
  return els.get(id);
}
const ctx = {
  document: { getElementById: getEl, querySelectorAll: () => [], addEventListener: () => {} },
  fetch: async () => { throw new Error('no network in unit test'); },
  console, String, Number, Array, Object, Date, Math, JSON, encodeURIComponent,
};
ctx.globalThis = ctx;
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), ctx);
function render(data) {
  ctx.__WORLD_OBSERVATORY_RENDER__.renderViewE({ live_interfaces: {
    cockpit_memory_bridge: {
      state: 'NORMAL', state_label: '正常', note: 'Cockpit memory bridge healthy',
      data,
    },
  } });
  return getEl('knowledge-interfaces').innerHTML;
}
function assertDegraded(html, label, mustMention) {
  if (html.includes('data-state="NORMAL"') || html.includes('健康') || html.includes('healthy')
      || !html.includes('仅演示数据') || !html.includes('生产召回未就绪')
      || !html.includes('接口状态 正常') || !html.includes(mustMention)) {
    throw new Error(label + ' memory bridge was presented as healthy: ' + html);
  }
}
// mixed + neo4j 不可用：与 fixture 分支同语义
assertDegraded(render({ data_mode: 'mixed', neo4j_available: false, neo4j_recall: false, live_backends: [] }),
  'mixed+backend-unavailable', 'mixed 数据（部分后端 fixture）');
// mixed + neo4j 自报可用：mos 仍声明非生产数据，部分后端仍是 fixture，必须降级
assertDegraded(render({ data_mode: 'mixed', neo4j_available: true, neo4j_recall: true, live_backends: ['neo4j'] }),
  'mixed+partial-backends', 'mixed 数据（部分后端 fixture）');
// live + neo4j 显式不可用：保留候选的“生产召回未就绪”降级
let html = render({ data_mode: 'live', neo4j_available: false, neo4j_recall: false, live_backends: [] });
if (html.includes('data-state="NORMAL"') || html.includes('健康') || !html.includes('生产召回未就绪') || !html.includes('生产知识召回不可用')) {
  throw new Error('live+backend-unavailable memory bridge was presented as healthy: ' + html);
}
console.log(JSON.stringify({ mixed_mode_honesty_passed: true }));
"""
    proc = subprocess.run(["node", "-e", node_script, str(js_path)], capture_output=True, text=True, check=True, timeout=60)
    assert json.loads(proc.stdout)["mixed_mode_honesty_passed"] is True


def test_cockpit_unknown_non_live_mode_degrades_and_missing_fields_fail_closed():
    """未知非 live 模式降级；缺字段 fail-closed：缺/非字符串 data_mode 或 neo4j 旗非严格 true 一律降级。"""
    js_path = REPO_ROOT / "world_observatory/web/world.js"
    node_script = r"""
const fs = require('fs');
const vm = require('vm');
const els = new Map();
function getEl(id) {
  if (!els.has(id)) els.set(id, { id, innerHTML: '', textContent: '', value: '', addEventListener() {}, classList: { toggle() {}, add() {}, remove() {} } });
  return els.get(id);
}
const ctx = {
  document: { getElementById: getEl, querySelectorAll: () => [], addEventListener: () => {} },
  fetch: async () => { throw new Error('no network in unit test'); },
  console, String, Number, Array, Object, Date, Math, JSON, encodeURIComponent,
};
ctx.globalThis = ctx;
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), ctx);
function render(data) {
  ctx.__WORLD_OBSERVATORY_RENDER__.renderViewE({ live_interfaces: {
    cockpit_memory_bridge: {
      state: 'NORMAL', state_label: '正常', note: 'Cockpit memory bridge healthy',
      data,
    },
  } });
  return getEl('knowledge-interfaces').innerHTML;
}
function assertDegraded(html, label, mustInclude) {
  if (html.includes('data-state="NORMAL"') || html.includes('健康') || html.includes('healthy')
      || html.includes('Cockpit memory bridge healthy')
      || !html.includes('接口状态 正常')
      || !html.includes(mustInclude)) {
    throw new Error(label + ' was presented as healthy: ' + html);
  }
}
function assertUnknownNonLiveDegraded(html, mode) {
  if (!html.includes('仅演示数据') || !html.includes('生产召回未就绪')
      || !html.includes(mode + ' 数据')) {
    throw new Error('unknown non-live mode ' + mode + ' missing demo degradation copy: ' + html);
  }
  assertDegraded(html, 'unknown non-live mode ' + mode, mode + ' 数据');
}
// 其他非空非 live 取值（已知外的 staging / 任意未知字符串）同样降级，即便 neo4j 自报可用
assertUnknownNonLiveDegraded(render({ data_mode: 'staging', neo4j_available: true, neo4j_recall: true, live_backends: ['neo4j'] }), 'staging');
assertUnknownNonLiveDegraded(render({ data_mode: 'some-unknown-mode', neo4j_available: true, neo4j_recall: true, live_backends: ['neo4j'] }), 'some-unknown-mode');
// data_mode 缺省 / 非字符串（数字、null、空串）：fail-closed 降级为「数据模式未证实」
function assertModeUnverified(html, label) {
  assertDegraded(html, label, '数据模式未证实');
  if (!html.includes('数据模式未证实（data_mode 缺失或非字符串）')) {
    throw new Error(label + ' missing mode-unverified reason: ' + html);
  }
}
assertModeUnverified(render({ neo4j_available: true, neo4j_recall: true, live_backends: ['neo4j'] }), 'missing data_mode');
assertModeUnverified(render({ data_mode: 42, neo4j_available: true, neo4j_recall: true, live_backends: ['neo4j'] }), 'numeric data_mode');
assertModeUnverified(render({ data_mode: null, neo4j_available: true, neo4j_recall: true, live_backends: ['neo4j'] }), 'null data_mode');
assertModeUnverified(render({ data_mode: '', neo4j_available: true, neo4j_recall: true, live_backends: ['neo4j'] }), 'empty-string data_mode');
assertModeUnverified(render({}), 'empty data object');
// live 但 neo4j 旗标缺失或非严格 true（0 / 1 / 'true' / 'false' / null）：一律 fail-closed
function assertLiveFlagsUnverified(html, label) {
  assertDegraded(html, label, '未严格为 true');
  if (!html.includes('生产召回未就绪') || !html.includes('生产知识召回不可用')) {
    throw new Error(label + ' missing recall-unverified copy: ' + html);
  }
}
assertLiveFlagsUnverified(render({ data_mode: 'live' }), 'live without flags');
assertLiveFlagsUnverified(render({ data_mode: 'live', neo4j_available: true }), 'live missing neo4j_recall');
assertLiveFlagsUnverified(render({ data_mode: 'live', neo4j_recall: true }), 'live missing neo4j_available');
assertLiveFlagsUnverified(render({ data_mode: 'live', neo4j_available: 1, neo4j_recall: true }), 'neo4j_available=1');
assertLiveFlagsUnverified(render({ data_mode: 'live', neo4j_available: 'true', neo4j_recall: true }), 'neo4j_available string');
assertLiveFlagsUnverified(render({ data_mode: 'live', neo4j_available: 'false', neo4j_recall: 'false' }), 'neo4j flags string false');
assertLiveFlagsUnverified(render({ data_mode: 'live', neo4j_available: null, neo4j_recall: null }), 'neo4j flags null');
assertLiveFlagsUnverified(render({ data_mode: 'live', neo4j_available: 0, neo4j_recall: 0 }), 'neo4j flags 0');
assertLiveFlagsUnverified(render({ data_mode: 'live', neo4j_available: true, neo4j_recall: false }), 'neo4j_recall false');
// 唯一健康路径：data_mode === 'live' 且两旗严格 === true
const healthy = render({ data_mode: 'live', neo4j_available: true, neo4j_recall: true, live_backends: ['neo4j'] });
if (!healthy.includes('data-state="NORMAL"') || !healthy.includes('健康')
    || healthy.includes('仅演示数据') || healthy.includes('生产召回未就绪') || healthy.includes('数据模式未证实')) {
  throw new Error('verified live health path regressed: ' + healthy);
}
console.log(JSON.stringify({ unknown_mode_and_fail_closed_semantics_passed: true }));
"""
    proc = subprocess.run(["node", "-e", node_script, str(js_path)], capture_output=True, text=True, check=True, timeout=60)
    assert json.loads(proc.stdout)["unknown_mode_and_fail_closed_semantics_passed"] is True


def test_knowledge_layer_cockpit_producer_is_fail_closed_on_missing_honesty_fields(monkeypatch, tmp_path: Path):
    """生产者不得在缺诚实性字段（data_mode/neo4j_*）时发 NORMAL+ok。"""
    from world_observatory import knowledge_layer

    def fake_get(url: str, timeout: float = 2.5):
        if url.endswith("/api/memory/status"):
            return 200, next(payloads), None
        return 0, None, "connection refused"

    payloads = iter(
        [
            {"ok": True},
            {"ok": True, "data_mode": "live"},
            {"ok": True, "data_mode": "live", "neo4j_available": True},
            {"ok": True, "data_mode": "live", "neo4j_available": True, "neo4j_recall": "true"},
            {"ok": True, "data_mode": "live", "neo4j_available": 1, "neo4j_recall": True},
            {"ok": True, "data_mode": "fixture", "neo4j_available": True, "neo4j_recall": True},
            {"ok": True, "data_mode": "live", "neo4j_available": False, "neo4j_recall": False},
            {"ok": False, "data_mode": "live", "neo4j_available": True, "neo4j_recall": True, "error": "boom"},
            {"ok": True, "data_mode": "live", "neo4j_available": True, "neo4j_recall": True},
        ]
    )
    monkeypatch.setattr(knowledge_layer, "_http_get_json", fake_get)

    envs = []
    for _ in range(9):
        proj = knowledge_layer.build_knowledge_projection(tmp_path, enable_live_http=True)
        envs.append(proj["live_interfaces"]["cockpit_memory_bridge"])

    for idx in range(7):
        assert envs[idx]["state"] == "ANOMALY", envs[idx]
        assert "fail-closed" in envs[idx]["note"], envs[idx]
    assert envs[0]["note"].endswith("data_mode=None); not production knowledge") or "data_mode=None" in envs[0]["note"]
    assert "data_mode='fixture'" in envs[5]["note"]
    assert "not strictly true" in envs[1]["note"] or "not strictly true" in envs[4]["note"]
    # ok=false 仍走 error 分支
    assert "Cockpit memory bridge error: boom" in envs[7]["note"]
    # 唯一健康路径：ok=true + live + 两旗严格 true
    assert envs[8]["state"] == "NORMAL", envs[8]
    assert envs[8]["note"] == "Cockpit memory bridge healthy"


def test_knowledge_layer_cockpit_ok_string_false_is_not_healthy(monkeypatch, tmp_path: Path):
    """字符串 "false" 不得被真值转换提升为健康响应。"""
    from world_observatory import knowledge_layer

    def fake_get(url: str, timeout: float = 2.5):
        if url.endswith("/api/memory/status"):
            return 200, {
                "ok": "false",
                "data_mode": "live",
                "neo4j_available": True,
                "neo4j_recall": True,
            }, None
        return 0, None, "connection refused"

    monkeypatch.setattr(knowledge_layer, "_http_get_json", fake_get)
    proj = knowledge_layer.build_knowledge_projection(tmp_path, enable_live_http=True)

    env = proj["live_interfaces"]["cockpit_memory_bridge"]
    assert env["state"] == "ANOMALY", env
    assert env["state"] != "NORMAL"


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


@pytest.mark.parametrize("nonfinite_number", ["NaN", "Infinity", "-Infinity", "1e999"])
def test_fcrp_route_returns_error_envelope_for_nonfinite_json(
    tmp_path: Path, nonfinite_number: str
):
    """Non-finite JSON constants must not break strict HTTP JSON serialization."""
    receipt = tmp_path / (
        "genesis-collaboration/evidence/"
        "track-i-federated-config-projection-readback-20261207T0007CST.json"
    )
    receipt.parent.mkdir(parents=True)
    receipt.write_text(
        '{"observed_at":"2026-12-09T00:00:00Z","assessment":'
        '{"federated_config_readonly_projection_implementation":"OK",'
        f'"recovery_status":{nonfinite_number}}},"fleet_ops":{{}}}}',
        encoding="utf-8",
    )

    handler = make_handler(tmp_path, enable_live_http=False)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/observatory/fcrp", headers={"Host": f"127.0.0.1:{port}"})
        response = conn.getresponse()
        body = response.read()
        payload = json.loads(body)
        assert response.status == 200
        assert payload["state"] == "ERROR"
        assert payload["freshness"] == "UNKNOWN"
        assert "有效 UTF-8 JSON" in payload["data"]["reason"]
        json.dumps(payload, allow_nan=False)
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
        timeout=60,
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
        timeout=60,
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
        timeout=60,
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
        timeout=60,
    )
    assert json.loads(p_ok.stdout)["stage"] == "thought"

    outside_md = outside_dir / "escape.md"
    p_exp_bad = subprocess.run(
        [sys.executable, "-B", "-m", "creator_lab.workbench", "export", "--allowed-root", str(lab_root), "--store", str(valid_store), "--topic", "T1", "--out", str(outside_md)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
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
        timeout=60,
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


# --- 8. J01-C1 Amendment 01: Fleet Ops /api/service-health Consumer Semantics & View A Visibility ---


def _source_shaped_shadow_coverage(now_epoch: int, *, state: str = "FRESH", unpaired_host: str | None = None) -> dict:
    """A successful producer-shaped shadow projection, including bounded consumer facts."""
    hosts = ("infra-ops-01", "infra-net-01", "exec-host-01", "vm-code-01", "vm-browser-01")
    routes = {"infra-ops-01": "local", "infra-net-01": "lan", "exec-host-01": "lan", "vm-code-01": "lan", "vm-browser-01": "lan"}
    projected_hosts, history_hosts = {}, {}
    for host in hosts:
        paired = host != unpaired_host
        projected_hosts[host] = {
            "state": "SAMPLED", "reason": None, "observed_at": now_epoch, "route": routes[host],
            "pair_state": "PAIRED" if paired else "UNPAIRED", "pair_reason": None,
            "m6_observed_at": now_epoch if paired else None,
        }
        history_hosts[host] = {
            "site_paired_samples": 1, "m6_paired_samples": 1 if paired else 0,
            "matched_pairs": 1 if paired else 0, "paired_cycles": 1 if paired else 0,
            "unpaired_cycles": 0 if paired else 1,
        }
    totals = {field: sum(row[field] for row in history_hosts.values()) for field in next(iter(history_hosts.values()))}
    paired_hosts = len(hosts) if unpaired_host is None else len(hosts) - 1
    return {
        "state": state, "scope": "partial", "source": "infra-ops-01", "central_source": "control-01",
        "observed_at": now_epoch, "compared_at": now_epoch, "age_seconds": 20,
        "reason": None, "comparison_reason": None, "hosts": projected_hosts,
        "counts": {"sampled_hosts": len(hosts), "paired_hosts": paired_hosts, "source_reasons": {}, "pair_reasons": {}},
        "coverage": {
            "started_at": now_epoch - 120, "window_seconds": 604_800,
            "has_pairs_for_all_hosts": unpaired_host is None, "hosts": history_hosts, "totals": totals,
        },
    }


def test_j01_amendment01_view_a_and_view_b_parity_for_live_degraded_and_healthy_payloads(monkeypatch, tmp_path: Path):
    """J01-C1 Amendment 01: HTTP 200 with nested DEGRADED shadow_coverage/open_service NEVER yields NORMAL or age=0."""
    from world_observatory import collectors

    now_epoch = int(datetime.now(timezone.utc).timestamp()) - 39

    # Case 1: Live degraded shape (FRESH age=39, shadow_coverage=DEGRADED 0/5 paired, open_service=1)
    degraded_payload = {
        "state": "FRESH",
        "observed_at": now_epoch,
        "age_seconds": 39,
        "shadow_coverage": {
            "state": "DEGRADED",
            "reason": "incomplete_cycle",
            "counts": {"sampled_hosts": 5, "paired_hosts": 0, "source_reasons": {}, "pair_reasons": {"invalid_central_envelope": 5}},
        },
        "service_incidents": {
            "mode": "shadow", "ledger_status": "FRESH", "updated_at": now_epoch, "age_seconds": 39,
            "counts": {"open_service": 1, "open_source": 0, "events": 128},
        },
    }

    monkeypatch.setattr(collectors, "_probe_http", lambda url, timeout=2.0, parse_json=True: (200, degraded_payload, None))
    view_a_env = collectors._probe_service_liveness(
        "HawkUI-Fleet", "http://127.0.0.1:3000/api/service-health", role="设备与服务实时监控", enable_live_http=True
    )
    view_b = collectors.collect_view_b_topology(tmp_path, enable_live_http=True)
    view_b_env = view_b["service_health"]

    for env in (view_a_env, view_b_env):
        assert env["state"] == "ANOMALY"
        assert env["freshness"] == "FRESH"
        assert env["age_seconds"] == 39
        assert env["source_time_utc"] is not None
        assert "shadow_coverage=DEGRADED" in env["note"]
        assert "0/5 paired" in env["note"]
        assert "open_service=1" in env["note"]
        deg = env["data"]["degradation_summary"]
        assert deg["shadow_coverage"]["state"] == "DEGRADED"
        assert deg["shadow_coverage"]["counts"]["paired_hosts"] == 0
        assert deg["service_incidents"]["counts"]["open_service"] == 1

    # Case 2: Fresh all-healthy payload -> NORMAL + FRESH + real age_seconds
    healthy_payload = {
        "state": "FRESH",
        "observed_at": now_epoch,
        "age_seconds": 39,
        "shadow_coverage": _source_shaped_shadow_coverage(now_epoch + 19),
        "service_incidents": {
            "mode": "shadow", "ledger_status": "FRESH", "updated_at": now_epoch + 19, "age_seconds": 20,
            "counts": {"open_service": 0, "open_source": 0, "events": 0},
        },
        "endpoints": {"gateway": {"status": "PASS"}},
    }
    monkeypatch.setattr(collectors, "_probe_http", lambda url, timeout=2.0, parse_json=True: (200, healthy_payload, None))
    ok_a = collectors._probe_service_liveness(
        "HawkUI-Fleet", "http://127.0.0.1:3000/api/service-health", role="设备与服务实时监控", enable_live_http=True
    )
    ok_b = collectors.collect_view_b_topology(tmp_path, enable_live_http=True)["service_health"]
    for env in (ok_a, ok_b):
        assert env["state"] == "NORMAL"
        assert env["freshness"] == "FRESH"
        assert env["age_seconds"] == 39
        assert env["source_time_utc"] is not None


def test_j01_amendment01_preserves_producer_shaped_nested_shadow_and_incident_facts(monkeypatch, tmp_path: Path):
    """Both views consume the nested Fleet Ops contract without flattening or inventing zeroes."""
    from world_observatory import collectors

    now_epoch = int(datetime.now(timezone.utc).timestamp()) - 20
    shadow = _source_shaped_shadow_coverage(now_epoch, state="DEGRADED", unpaired_host="infra-net-01")
    shadow.update({"reason": "incomplete_cycle", "comparison_reason": "pair_mismatch"})
    shadow["hosts"]["infra-net-01"]["pair_reason"] = "invalid_central_envelope"
    shadow["counts"]["source_reasons"] = {"stale": 1}
    shadow["counts"]["pair_reasons"] = {"invalid_central_envelope": 1}
    payload = {
        "state": "FRESH", "observed_at": now_epoch, "age_seconds": 20,
        "shadow_coverage": shadow,
        "service_incidents": {
            "mode": "shadow", "ledger_status": "STALE", "updated_at": now_epoch - 880, "age_seconds": 900,
            "counts": {"open_service": 2, "open_source": 1, "events": 3},
        },
    }

    def probe(url, timeout=2.0, parse_json=True):
        return (200, payload, None) if url.endswith("/api/service-health") else (200, {"hosts": []}, None)

    monkeypatch.setattr(collectors, "_probe_http", probe)
    view_a = collectors._probe_service_liveness(
        "HawkUI-Fleet", "http://127.0.0.1:3000/api/service-health", role="设备与服务实时监控", enable_live_http=True
    )
    view_b = collectors.collect_view_b_topology(tmp_path, enable_live_http=True)["service_health"]
    for env in (view_a, view_b):
        summary = env["data"]["degradation_summary"]
        shadow = summary["shadow_coverage"]
        assert env["state"] == "ANOMALY"
        assert shadow["counts"]["sampled_hosts"] == 5
        assert shadow["counts"]["paired_hosts"] == 4
        assert shadow["counts"]["pair_reasons"] == {"invalid_central_envelope": 1}
        assert shadow["observed_at_utc"] is not None
        assert shadow["age_seconds"] == 20
        assert shadow["freshness"] == "FRESH"
        assert shadow["hosts"]["infra-net-01"]["pair_state"] == "UNPAIRED"
        assert shadow["hosts"]["infra-net-01"]["pair_reason"] == "invalid_central_envelope"
        assert shadow["hosts"]["infra-net-01"]["observed_at_utc"] is not None
        assert shadow["hosts"]["infra-ops-01"]["m6_observed_at_utc"] is not None
        assert shadow["coverage"]["started_at_utc"] is not None
        assert shadow["coverage"]["window_seconds"] == 604_800
        assert shadow["coverage"]["has_pairs_for_all_hosts"] is False
        assert shadow["coverage"]["hosts"]["infra-net-01"]["unpaired_cycles"] == 1
        assert shadow["coverage"]["totals"]["matched_pairs"] == 4
        assert "route" not in json.dumps(shadow)
        incidents = summary["service_incidents"]
        assert incidents["ledger_status"] == "STALE"
        assert incidents["updated_at_utc"] is not None
        assert incidents["age_seconds"] == 900
        assert incidents["freshness"] == "STALE"
        assert incidents["counts"] == {"open_service": 2, "open_source": 1, "events": 3}
        assert "open_service=2" in env["note"]


def test_j01_amendment01_malformed_shadow_coverage_or_host_fields_are_unknown_in_both_views(monkeypatch, tmp_path: Path):
    """Missing required producer coverage/host fields are explicit unknowns, never fresh fallbacks."""
    from world_observatory import collectors

    now_epoch = int(datetime.now(timezone.utc).timestamp()) - 20
    missing_coverage = _source_shaped_shadow_coverage(now_epoch)
    del missing_coverage["coverage"]["totals"]
    malformed_coverage = _source_shaped_shadow_coverage(now_epoch)
    malformed_coverage["coverage"]["window_seconds"] = "604800"
    missing_host_time = _source_shaped_shadow_coverage(now_epoch)
    del missing_host_time["hosts"]["infra-net-01"]["m6_observed_at"]

    for shadow, expected_note in (
        (missing_coverage, "shadow_coverage.coverage=UNKNOWN"),
        (malformed_coverage, "shadow_coverage.coverage=UNKNOWN"),
        (missing_host_time, "shadow_coverage.hosts=UNKNOWN"),
    ):
        payload = {
            "state": "FRESH", "observed_at": now_epoch, "age_seconds": 20,
            "shadow_coverage": shadow,
            "service_incidents": {
                "mode": "shadow", "ledger_status": "FRESH", "updated_at": now_epoch, "age_seconds": 20,
                "counts": {"open_service": 0, "open_source": 0, "events": 0},
            },
        }
        monkeypatch.setattr(
            collectors, "_probe_http",
            lambda url, timeout=2.0, parse_json=True, _payload=payload: (200, _payload, None),
        )
        view_a = collectors._probe_service_liveness(
            "HawkUI-Fleet", "http://127.0.0.1:3000/api/service-health",
            role="设备与服务实时监控", enable_live_http=True,
        )
        view_b = collectors.collect_view_b_topology(tmp_path, enable_live_http=True)["service_health"]
        for env in (view_a, view_b):
            assert env["state"] == "ANOMALY"
            assert env["freshness"] == "FRESH"
            assert expected_note in env["note"]


def test_j01_amendment01_producer_stale_shadow_keeps_missing_time_unknown_in_both_views(monkeypatch, tmp_path: Path):
    """The producer's detail-free STALE projection cannot acquire consumer-synthesized timing."""
    from world_observatory import collectors

    payload = {
        "state": "FRESH", "observed_at": int(datetime.now(timezone.utc).timestamp()) - 20, "age_seconds": 20,
        "shadow_coverage": {
            "state": "STALE", "scope": "partial", "source": "infra-ops-01", "central_source": "control-01",
        },
    }
    monkeypatch.setattr(
        collectors, "_probe_http",
        lambda url, timeout=2.0, parse_json=True: (200, payload, None),
    )
    view_a = collectors._probe_service_liveness(
        "HawkUI-Fleet", "http://127.0.0.1:3000/api/service-health",
        role="设备与服务实时监控", enable_live_http=True,
    )
    view_b = collectors.collect_view_b_topology(tmp_path, enable_live_http=True)["service_health"]
    for env in (view_a, view_b):
        shadow = env["data"]["degradation_summary"]["shadow_coverage"]
        assert env["state"] == "ANOMALY"
        assert env["freshness"] == "FRESH"
        assert shadow["state"] == "STALE"
        assert shadow["observed_at_utc"] is None
        assert shadow["age_seconds"] is None
        assert shadow["freshness"] == "UNKNOWN"
        assert shadow["hosts"] is None and shadow["coverage"] is None
        assert "shadow_coverage=STALE" in env["note"]
        assert "shadow_coverage.hosts=UNKNOWN" in env["note"]
        assert "shadow_coverage.coverage=UNKNOWN" in env["note"]


def test_j01_amendment01_producer_unavailable_shadow_keeps_detail_unknown_in_both_views(monkeypatch, tmp_path: Path):
    """The producer's detail-free UNAVAILABLE projection cannot acquire consumer-synthesized facts."""
    from world_observatory import collectors

    payload = {
        "state": "FRESH", "observed_at": int(datetime.now(timezone.utc).timestamp()) - 20, "age_seconds": 20,
        "shadow_coverage": {
            "state": "UNAVAILABLE", "scope": "partial", "source": "infra-ops-01", "central_source": "control-01",
        },
    }
    monkeypatch.setattr(
        collectors, "_probe_http",
        lambda url, timeout=2.0, parse_json=True: (200, payload, None),
    )
    view_a = collectors._probe_service_liveness(
        "HawkUI-Fleet", "http://127.0.0.1:3000/api/service-health",
        role="设备与服务实时监控", enable_live_http=True,
    )
    view_b = collectors.collect_view_b_topology(tmp_path, enable_live_http=True)["service_health"]
    for env in (view_a, view_b):
        shadow = env["data"]["degradation_summary"]["shadow_coverage"]
        assert env["state"] == "ANOMALY"
        assert env["freshness"] == "FRESH"
        assert shadow["state"] == "UNAVAILABLE"
        assert shadow["observed_at_utc"] is None
        assert shadow["age_seconds"] is None
        assert shadow["freshness"] == "UNKNOWN"
        assert shadow["counts"] is None
        assert shadow["hosts"] is None and shadow["coverage"] is None
        assert "shadow_coverage=UNAVAILABLE" in env["note"]
        assert "shadow_coverage.counts=UNKNOWN" in env["note"]
        assert "shadow_coverage.hosts=UNKNOWN" in env["note"]
        assert "shadow_coverage.coverage=UNKNOWN" in env["note"]


def test_j01_amendment01_missing_nested_producer_counts_are_unknown_not_zero(monkeypatch, tmp_path: Path):
    """Absent producer `counts` is an explicit unknown rather than a synthetic zero incident count."""
    from world_observatory import collectors

    payload = {
        "state": "FRESH", "observed_at": int(datetime.now(timezone.utc).timestamp()) - 20, "age_seconds": 20,
        "shadow_coverage": {"state": "DEGRADED"},
        "service_incidents": {"mode": "shadow", "ledger_status": "FRESH"},
    }
    monkeypatch.setattr(
        collectors, "_probe_http",
        lambda url, timeout=2.0, parse_json=True: (200, payload, None) if url.endswith("/api/service-health") else (200, {"hosts": []}, None),
    )
    view_a = collectors._probe_service_liveness(
        "HawkUI-Fleet", "http://127.0.0.1:3000/api/service-health", role="设备与服务实时监控", enable_live_http=True
    )
    view_b = collectors.collect_view_b_topology(tmp_path, enable_live_http=True)["service_health"]
    for env in (view_a, view_b):
        summary = env["data"]["degradation_summary"]
        assert env["state"] == "ANOMALY"
        assert summary["shadow_coverage"]["counts"] is None
        assert summary["service_incidents"]["counts"] is None
        assert summary["service_incidents"]["freshness"] == "UNKNOWN"
        assert "open_service=0" not in env["note"]


def test_j01_amendment01_incomplete_shadow_hosts_fail_closed_in_both_views(monkeypatch, tmp_path: Path):
    """A 5/5 count cannot replace the producer's complete per-host coverage contract."""
    from world_observatory import collectors

    now_epoch = int(datetime.now(timezone.utc).timestamp()) - 20
    for hosts in (
        {},
        {"infra-net-01": {"state": "SAMPLED", "pair_state": "PAIRED", "reason": None, "pair_reason": None}},
    ):
        payload = {
            "state": "FRESH", "observed_at": now_epoch, "age_seconds": 20,
            "shadow_coverage": {
                "state": "FRESH", "observed_at": now_epoch, "age_seconds": 20,
                "counts": {"sampled_hosts": 5, "paired_hosts": 5, "source_reasons": {}, "pair_reasons": {}},
                "hosts": hosts,
            },
            "service_incidents": {
                "mode": "shadow", "ledger_status": "FRESH", "updated_at": now_epoch, "age_seconds": 20,
                "counts": {"open_service": 0, "open_source": 0, "events": 0},
            },
        }
        monkeypatch.setattr(
            collectors, "_probe_http",
            lambda url, timeout=2.0, parse_json=True, _payload=payload: (200, _payload, None),
        )
        view_a = collectors._probe_service_liveness(
            "HawkUI-Fleet", "http://127.0.0.1:3000/api/service-health",
            role="设备与服务实时监控", enable_live_http=True,
        )
        view_b = collectors.collect_view_b_topology(tmp_path, enable_live_http=True)["service_health"]
        for env in (view_a, view_b):
            shadow = env["data"]["degradation_summary"]["shadow_coverage"]
            assert env["state"] == "ANOMALY"
            assert env["freshness"] == "FRESH"
            assert shadow["counts"] == {"sampled_hosts": 5, "paired_hosts": 5, "source_reasons": {}, "pair_reasons": {}}
            assert shadow["hosts_complete"] is False
            assert "shadow_coverage.hosts=UNKNOWN" in env["note"]


def test_j01_amendment01_partial_incident_counts_are_unknown_not_zero_in_both_views(monkeypatch, tmp_path: Path):
    """A missing producer incident counter invalidates the whole count object, never a zero."""
    from world_observatory import collectors

    now_epoch = int(datetime.now(timezone.utc).timestamp()) - 20
    payload = {
        "state": "FRESH", "observed_at": now_epoch, "age_seconds": 20,
        "service_incidents": {
            "mode": "shadow", "ledger_status": "FRESH", "updated_at": now_epoch, "age_seconds": 20,
            "counts": {"open_service": 0, "open_source": 0},
        },
    }
    monkeypatch.setattr(
        collectors, "_probe_http",
        lambda url, timeout=2.0, parse_json=True: (200, payload, None),
    )
    view_a = collectors._probe_service_liveness(
        "HawkUI-Fleet", "http://127.0.0.1:3000/api/service-health",
        role="设备与服务实时监控", enable_live_http=True,
    )
    view_b = collectors.collect_view_b_topology(tmp_path, enable_live_http=True)["service_health"]
    for env in (view_a, view_b):
        incidents = env["data"]["degradation_summary"]["service_incidents"]
        assert env["state"] == "ANOMALY"
        assert env["freshness"] == "FRESH"
        assert incidents["counts"] is None
        assert "service_incidents.counts=UNKNOWN" in env["note"]
        assert "open_service=0" not in env["note"]


def test_j01_amendment01_unknown_top_level_state_or_status_fails_closed_in_both_views(monkeypatch, tmp_path: Path):
    """A current HTTP 200 payload with unknown source semantics is never NORMAL/FRESH."""
    from world_observatory import collectors

    now_epoch = int(datetime.now(timezone.utc).timestamp()) - 20
    cases = (
        {"state": "private-state-marker", "observed_at": now_epoch, "age_seconds": 20},
        {"state": "FRESH", "status": "private-status-marker", "observed_at": now_epoch, "age_seconds": 20},
    )
    for payload in cases:
        monkeypatch.setattr(
            collectors,
            "_probe_http",
            lambda url, timeout=2.0, parse_json=True, payload=payload: (200, payload, None),
        )
        view_a = collectors._probe_service_liveness(
            "HawkUI-Fleet",
            "http://127.0.0.1:3000/api/service-health",
            role="设备与服务实时监控",
            enable_live_http=True,
        )
        view_b = collectors.collect_view_b_topology(tmp_path, enable_live_http=True)["service_health"]
        for env in (view_a, view_b):
            assert env["state"] == "UNKNOWN"
            assert env["freshness"] == "UNKNOWN"
            assert "private-state-marker" not in json.dumps(env, ensure_ascii=False)
            assert "private-status-marker" not in json.dumps(env, ensure_ascii=False)


def test_j01_amendment01_fail_closed_edge_cases_unavailable_stale_nested_and_missing_time(monkeypatch):
    """J01-C1 Amendment 01: UNAVAILABLE, STALE, INVALID/OVERDUE/UNREACHABLE, and missing/future time fail closed."""
    from world_observatory import collectors

    now_epoch = int(datetime.now(timezone.utc).timestamp()) - 25

    cases = [
        # Top-level UNAVAILABLE -> ANOMALY + UNKNOWN + age=None
        ({"state": "UNAVAILABLE", "observed_at": now_epoch, "age_seconds": 25}, "ANOMALY", "UNKNOWN", None),
        # Stale >600s without degradation -> STALE + STALE + age=900
        ({"state": "FRESH", "observed_at": now_epoch - 875, "age_seconds": 900}, "STALE", "STALE", 900),
        # Stale + degraded -> ANOMALY + STALE (anomaly never masked)
        ({"state": "STALE", "observed_at": now_epoch - 875, "age_seconds": 900, "shadow_coverage": {"state": "DEGRADED", "sampled_hosts": 5, "paired_hosts": 1}}, "ANOMALY", "STALE", 900),
        # Nested backup/endpoint failures -> ANOMALY + FRESH
        (
            {
                "state": "FRESH",
                "observed_at": now_epoch,
                "age_seconds": 25,
                "config_backup": {"status": "INVALID"},
                "respire_backup": {"status": "OVERDUE"},
                "unit_service_health": {"status": "UNREACHABLE"},
                "unit_endpoint_alerts": {"firing": 2},
                "endpoints": {"node-a": {"status": "DEGRADED"}},
            },
            "ANOMALY",
            "FRESH",
            25,
        ),
        # Missing age_seconds and observed_at -> fail closed UNKNOWN / UNKNOWN / None (never NORMAL/FRESH/0)
        ({"state": "FRESH"}, "UNKNOWN", "UNKNOWN", None),
        # Future skew > 5s with no age_seconds -> fail closed UNKNOWN
        ({"state": "FRESH", "observed_at": int(datetime.now(timezone.utc).timestamp()) + 3600}, "UNKNOWN", "UNKNOWN", None),
    ]

    for payload, exp_state, exp_fresh, exp_age in cases:
        monkeypatch.setattr(collectors, "_probe_http", lambda url, timeout=2.0, parse_json=True, _p=payload: (200, _p, None))
        env = collectors._probe_service_liveness(
            "HawkUI-Fleet", "http://127.0.0.1:3000/api/service-health", role="设备与服务实时监控", enable_live_http=True
        )
        assert env["state"] == exp_state, f"payload={payload} got state={env['state']}"
        assert env["freshness"] == exp_fresh, f"payload={payload} got freshness={env['freshness']}"
        assert env["age_seconds"] == exp_age, f"payload={payload} got age={env['age_seconds']}"


def test_j01_amendment01_world_js_renders_degradation_and_source_age_with_xss_escaping():
    """J01-C1 Amendment 01: View A service card renders source age, shadow_coverage, incidents, and escapes XSS."""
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
  document: { getElementById: getEl, querySelectorAll: () => [], addEventListener: () => {} },
  fetch: async () => { throw new Error('offline'); },
  console, String, Number, Array, Object, Date, Math, JSON, encodeURIComponent,
};
ctx.globalThis = ctx;
vm.runInNewContext(code, ctx);
const api = ctx.__WORLD_OBSERVATORY_RENDER__;
const hostile = '<img src=x onerror="pwn()">';

api.renderViewA({
  phase: { stage: 'P0.4+', observatory_mode: 'READ_ONLY' },
  services: [{
    source: 'http://127.0.0.1:3000/api/service-health',
    state: 'ANOMALY',
    state_label: '异常',
    note: 'HawkUI service-health degraded (FRESH): shadow_coverage=DEGRADED (0/5 paired)',
    observed_at: '2026-12-07T01:50:00Z',
    source_time_utc: '2026-12-07T01:49:21Z',
    age_seconds: 39,
    freshness: 'FRESH',
    data: {
      name: hostile,
      role: '设备与服务实时监控',
      summary: {
        shadow_coverage: { state: 'DEGRADED', reason: 'summary-private-marker' },
      },
      degradation_summary: {
        source_state: 'FRESH',
        degradation_reasons: ['shadow_coverage=DEGRADED'],
        shadow_coverage: {
          state: 'DEGRADED',
          reason: 'invalid_central_envelope',
          counts: { sampled_hosts: 5, paired_hosts: 0, source_reasons: {}, pair_reasons: { invalid_central_envelope: 5 } },
        },
        service_incidents: { counts: { open_service: 1, open_source: 0, events: 1 } },
      },
    },
  }],
  cockpit_compute_freshness: { state: 'NORMAL', state_label: '正常', source_time_utc: '2026-12-07T01:49:00Z', age_seconds: 60, note: 'ok' },
  architecture_roles: {},
  pending_decisions: { decision_count: 0, p0_count: 0 },
  dag: { data: { work_packages: [] } },
  agy_capability: { data: {} },
});

const html = els.get('service-grid').innerHTML;
if (!html.includes('2026-12-07T01:49:21Z') || !html.includes('39s')) {
  throw new Error('Missing source_time_utc or age_seconds in View A card: ' + html);
}
if (!html.includes('shadow=DEGRADED (0/5 paired)') || !html.includes('invalid_central_envelope:5') || !html.includes('open_service=1')) {
  throw new Error('Missing structured degradation details in View A card: ' + html);
}
if (html.includes('<img src=x') || !html.includes('&lt;img src=x onerror=&quot;pwn()&quot;&gt;')) {
  throw new Error('XSS escaping failed in service card: ' + html);
}
api.renderViewA({
  services: [{
    source: 'http://127.0.0.1:3000/api/service-health',
    state: 'NORMAL', state_label: '正常', note: 'ok', observed_at: '2026-12-07T01:50:00Z', freshness: 'STALE',
    data: {
      name: 'HawkUI-Fleet',
      summary: { shadow_coverage: { state: 'DEGRADED', reason: 'summary-private-marker' } },
      degradation_summary: {
        shadow_coverage: {
          state: 'DEGRADED', reason: 'reason-private-marker',
          counts: { sampled_hosts: 5, paired_hosts: 0, source_reasons: {}, pair_reasons: { invalid_central_envelope: 5, 'pair-private-marker': 9 } },
        },
        service_incidents: { mode: 'mode-private-marker', counts: { open_service: 0, open_source: 0, events: 0 } },
        error: 'error-private-marker',
      },
    },
  }],
  phase: {}, architecture_roles: {}, pending_decisions: {}, dag: { data: {} }, agy_capability: { data: {} },
});
if (['summary-private-marker', 'reason-private-marker', 'pair-private-marker', 'mode-private-marker', 'error-private-marker'].some(
  (marker) => els.get('service-grid').innerHTML.includes(marker)
)) {
  throw new Error('View A rendered uncontracted health detail: ' + els.get('service-grid').innerHTML);
}
if (!els.get('service-grid').innerHTML.includes('invalid_central_envelope:5')) {
  throw new Error('View A omitted recognized pair reason: ' + els.get('service-grid').innerHTML);
}
if (!els.get('service-grid').innerHTML.includes('data-state="STALE"')) {
  throw new Error('View A visually promoted stale source data to NORMAL: ' + els.get('service-grid').innerHTML);
}
console.log(JSON.stringify({ view_a_degradation_and_xss_ok: true }));
"""
    proc = subprocess.run(["node", "-e", node_script, str(js_path)], capture_output=True, text=True, check=True, timeout=60)
    assert json.loads(proc.stdout)["view_a_degradation_and_xss_ok"] is True


def test_j01_amendment01_low1_non_dict_json_fails_closed_error_in_view_a_and_view_b(monkeypatch, tmp_path: Path):
    """LOW-1 regression: HTTP 200 with valid non-dict JSON on /api/service-health fails closed to ERROR in both views."""
    from world_observatory import collectors

    for non_dict_payload in ([], ["ok"], "ok", 123, True, False, None):
        monkeypatch.setattr(
            collectors,
            "_probe_http",
            lambda url, timeout=2.0, parse_json=True, _p=non_dict_payload: (200, _p, None),
        )
        view_a_env = collectors._probe_service_liveness(
            "HawkUI-Fleet",
            "http://127.0.0.1:3000/api/service-health",
            role="设备与服务实时监控",
            enable_live_http=True,
        )
        view_b_env = collectors.collect_view_b_topology(tmp_path, enable_live_http=True)["service_health"]
        for env in (view_a_env, view_b_env):
            assert env["state"] == "ERROR", f"payload={non_dict_payload!r} got state={env['state']}"
            assert env["freshness"] == "UNKNOWN", f"payload={non_dict_payload!r} got freshness={env['freshness']}"
            assert env["age_seconds"] is None, f"payload={non_dict_payload!r} got age={env['age_seconds']}"
            assert env["source_time_utc"] is None, f"payload={non_dict_payload!r} got source_time={env['source_time_utc']}"
        if non_dict_payload is not None:
            assert type(non_dict_payload).__name__ in view_a_env["note"]


def test_j01_amendment01_missing_invalid_or_future_source_time_with_age_fails_closed(monkeypatch, tmp_path: Path):
    """A reported age cannot substitute for a missing, invalid, or future source observation time."""
    from world_observatory import collectors

    now_epoch = int(datetime.now(timezone.utc).timestamp())
    payloads = [
        {"state": "FRESH", "age_seconds": 39},
        {"state": "FRESH", "observed_at": "not-a-timestamp", "age_seconds": 39},
        {"state": "FRESH", "observed_at": now_epoch + 3600, "age_seconds": 39},
    ]

    for payload in payloads:
        monkeypatch.setattr(
            collectors,
            "_probe_http",
            lambda url, timeout=2.0, parse_json=True, _payload=payload: (200, _payload, None),
        )
        view_a = collectors._probe_service_liveness(
            "HawkUI-Fleet",
            "http://127.0.0.1:3000/api/service-health",
            role="设备与服务实时监控",
            enable_live_http=True,
        )
        view_b = collectors.collect_view_b_topology(tmp_path, enable_live_http=True)["service_health"]
        for env in (view_a, view_b):
            assert env["state"] == "UNKNOWN"
            assert env["freshness"] == "UNKNOWN"
            assert env["age_seconds"] is None
            assert env["source_time_utc"] is None


def test_j01_amendment01_invalid_preferred_observed_at_cannot_fall_back_to_legacy_time(monkeypatch, tmp_path: Path):
    """An explicitly invalid or future observed_at cannot be masked by a valid legacy timestamp."""
    from world_observatory import collectors

    now_epoch = int(datetime.now(timezone.utc).timestamp())
    payloads = [
        {"state": "FRESH", "observed_at": "invalid", "ts": datetime.fromtimestamp(now_epoch - 20, timezone.utc).isoformat(), "age_seconds": 20},
        {"state": "FRESH", "observed_at": now_epoch + 3600, "generated_at": datetime.fromtimestamp(now_epoch - 20, timezone.utc).isoformat(), "age_seconds": 20},
    ]
    for payload in payloads:
        monkeypatch.setattr(
            collectors,
            "_probe_http",
            lambda url, timeout=2.0, parse_json=True, _payload=payload: (200, _payload, None),
        )
        view_a = collectors._probe_service_liveness(
            "HawkUI-Fleet",
            "http://127.0.0.1:3000/api/service-health",
            role="设备与服务实时监控",
            enable_live_http=True,
        )
        view_b = collectors.collect_view_b_topology(tmp_path, enable_live_http=True)["service_health"]
        for env in (view_a, view_b):
            assert env["state"] == "UNKNOWN"
            assert env["freshness"] == "UNKNOWN"
            assert env["age_seconds"] is None
            assert env["source_time_utc"] is None


def test_j01_amendment01_fractional_age_seconds_fails_closed_in_both_views(monkeypatch, tmp_path: Path):
    """Fractional age_seconds is invalid; it must not be truncated to a healthy zero-second age."""
    from world_observatory import collectors

    payload = {
        "state": "FRESH",
        "observed_at": int(datetime.now(timezone.utc).timestamp()) - 20,
        "age_seconds": 0.5,
    }
    monkeypatch.setattr(
        collectors,
        "_probe_http",
        lambda url, timeout=2.0, parse_json=True: (200, payload, None),
    )
    view_a = collectors._probe_service_liveness(
        "HawkUI-Fleet",
        "http://127.0.0.1:3000/api/service-health",
        role="设备与服务实时监控",
        enable_live_http=True,
    )
    view_b = collectors.collect_view_b_topology(tmp_path, enable_live_http=True)["service_health"]
    for env in (view_a, view_b):
        assert env["state"] == "ERROR"
        assert env["freshness"] == "UNKNOWN"
        assert env["age_seconds"] is None
        assert "age_seconds=non_integral" in env["data"]["degradation_summary"]["degradation_reasons"]


def test_j01_amendment01_top_level_degradation_states_never_project_normal(monkeypatch):
    """Explicit unhealthy upstream state tokens must survive a fresh age reading."""
    from world_observatory import collectors

    now_epoch = int(datetime.now(timezone.utc).timestamp()) - 20
    for state in ("DEGRADED", "INVALID", "OVERDUE", "UNREACHABLE"):
        payload = {"state": state, "observed_at": now_epoch, "age_seconds": 20}
        monkeypatch.setattr(
            collectors,
            "_probe_http",
            lambda url, timeout=2.0, parse_json=True, _payload=payload: (200, _payload, None),
        )
        env = collectors._probe_service_liveness(
            "HawkUI-Fleet",
            "http://127.0.0.1:3000/api/service-health",
            role="设备与服务实时监控",
            enable_live_http=True,
        )
        assert env["state"] == "ANOMALY", f"state={state} projected as {env['state']}"
        assert env["freshness"] == "FRESH"


def test_j01_amendment01_top_level_stale_status_remains_stale_in_both_views(monkeypatch, tmp_path: Path):
    """A fresh transport response cannot promote an upstream status=STALE payload."""
    from world_observatory import collectors

    now_epoch = int(datetime.now(timezone.utc).timestamp()) - 20
    payload = {
        "state": "FRESH",
        "status": "STALE",
        "observed_at": now_epoch,
        "age_seconds": 20,
    }

    def probe(url, timeout=2.0, parse_json=True):
        if url.endswith("/api/service-health"):
            return 200, payload, None
        return 200, {"hosts": []}, None

    monkeypatch.setattr(collectors, "_probe_http", probe)
    view_a = collectors._probe_service_liveness(
        "HawkUI-Fleet",
        "http://127.0.0.1:3000/api/service-health",
        role="设备与服务实时监控",
        enable_live_http=True,
    )
    view_b = collectors.collect_view_b_topology(tmp_path, enable_live_http=True)["service_health"]

    for env in (view_a, view_b):
        assert env["state"] == "STALE"
        assert env["freshness"] == "STALE"
        assert env["age_seconds"] == 20
        assert env["data"]["degradation_summary"]["source_status"] == "STALE"


def test_j01_amendment01_age_and_source_time_mismatch_fails_closed_in_both_views(monkeypatch, tmp_path: Path):
    """Conflicting age_seconds and observed_at cannot make either view report healthy freshness."""
    from world_observatory import collectors

    now_epoch = int(datetime.now(timezone.utc).timestamp())
    payloads = [
        {"state": "FRESH", "observed_at": now_epoch - 900, "age_seconds": 39},
        {"state": "FRESH", "observed_at": now_epoch - 39, "age_seconds": 900},
    ]
    for payload in payloads:
        monkeypatch.setattr(
            collectors,
            "_probe_http",
            lambda url, timeout=2.0, parse_json=True, _payload=payload: (200, _payload, None),
        )
        view_a = collectors._probe_service_liveness(
            "HawkUI-Fleet",
            "http://127.0.0.1:3000/api/service-health",
            role="设备与服务实时监控",
            enable_live_http=True,
        )
        view_b = collectors.collect_view_b_topology(tmp_path, enable_live_http=True)["service_health"]
        for env in (view_a, view_b):
            assert env["state"] == "ANOMALY"
            assert env["freshness"] == "UNKNOWN"
            assert env["age_seconds"] is None
            assert "age_timestamp_mismatch" in env["note"]


def test_j01_amendment01_nested_source_time_age_mismatch_fails_closed_in_both_views(monkeypatch, tmp_path: Path):
    """Fresh parent data cannot mask contradictory nested producer timing."""
    from world_observatory import collectors

    now_epoch = int(datetime.now(timezone.utc).timestamp())
    current_epoch = now_epoch - 20
    complete_hosts = {
        host: {
            "state": "SAMPLED",
            "pair_state": "PAIRED",
            "reason": None,
            "pair_reason": None,
            "observed_at": current_epoch,
            "m6_observed_at": current_epoch,
        }
        for host in collectors.SHADOW_HOSTS
    }
    complete_coverage_rows = {
        host: {
            "site_paired_samples": 1,
            "m6_paired_samples": 1,
            "matched_pairs": 1,
            "paired_cycles": 1,
            "unpaired_cycles": 0,
        }
        for host in collectors.SHADOW_HOSTS
    }
    complete_shadow = {
        "state": "FRESH",
        "observed_at": current_epoch,
        "age_seconds": 20,
        "counts": {"sampled_hosts": 5, "paired_hosts": 5, "source_reasons": {}, "pair_reasons": {}},
        "hosts": complete_hosts,
        "coverage": {
            "started_at": current_epoch,
            "window_seconds": 604800,
            "has_pairs_for_all_hosts": True,
            "hosts": complete_coverage_rows,
            "totals": {
                "site_paired_samples": 5,
                "m6_paired_samples": 5,
                "matched_pairs": 5,
                "paired_cycles": 5,
                "unpaired_cycles": 0,
            },
        },
    }
    complete_incidents = {
        "mode": "shadow",
        "ledger_status": "FRESH",
        "updated_at": current_epoch,
        "age_seconds": 20,
        "counts": {"open_service": 0, "open_source": 0, "events": 0},
    }
    cases = (
        ("shadow_coverage", "observed_at", "age_seconds", "shadow_coverage"),
        ("service_incidents", "updated_at", "age_seconds", "service_incidents"),
    )
    for nested_key, timestamp_key, age_key, summary_key in cases:
        shadow = dict(complete_shadow)
        incidents = dict(complete_incidents)
        target = shadow if nested_key == "shadow_coverage" else incidents
        target[timestamp_key] = now_epoch - 900
        target[age_key] = 20
        payload = {
            "state": "FRESH",
            "observed_at": current_epoch,
            "age_seconds": 20,
            "shadow_coverage": shadow,
            "service_incidents": incidents,
        }
        monkeypatch.setattr(
            collectors,
            "_probe_http",
            lambda url, timeout=2.0, parse_json=True, _payload=payload: (200, _payload, None),
        )
        view_a = collectors._probe_service_liveness(
            "HawkUI-Fleet",
            "http://127.0.0.1:3000/api/service-health",
            role="设备与服务实时监控",
            enable_live_http=True,
        )
        view_b = collectors.collect_view_b_topology(tmp_path, enable_live_http=True)["service_health"]
        for env in (view_a, view_b):
            nested = env["data"]["degradation_summary"][summary_key]
            assert env["state"] == "ANOMALY"
            assert env["freshness"] == "FRESH"
            assert nested["age_seconds"] is None
            assert nested["freshness"] == "UNKNOWN"


def test_j01_amendment01_extreme_integer_timestamp_and_age_fail_closed_in_both_views(monkeypatch, tmp_path: Path):
    """JSON-representable extreme integers cannot raise or project a healthy status."""
    from world_observatory import collectors

    now_epoch = int(datetime.now(timezone.utc).timestamp()) - 20
    cases = [
        ({"state": "FRESH", "observed_at": 10**400, "age_seconds": 20}, "UNKNOWN"),
        ({"state": "FRESH", "observed_at": now_epoch, "age_seconds": 10**400}, "ERROR"),
    ]

    for payload, expected_state in cases:
        monkeypatch.setattr(
            collectors,
            "_probe_http",
            lambda url, timeout=2.0, parse_json=True, _payload=payload: (200, _payload, None),
        )
        view_a = collectors._probe_service_liveness(
            "HawkUI-Fleet",
            "http://127.0.0.1:3000/api/service-health",
            role="设备与服务实时监控",
            enable_live_http=True,
        )
        view_b = collectors.collect_view_b_topology(tmp_path, enable_live_http=True)["service_health"]
        for env in (view_a, view_b):
            assert env["state"] == expected_state
            assert env["freshness"] == "UNKNOWN"
            assert env["age_seconds"] is None


def test_j01_amendment01_extreme_service_incident_counts_fail_closed_in_both_views(monkeypatch, tmp_path: Path):
    """Unrepresentable incident counters become explicit anomalies instead of raising or zeroing out."""
    from world_observatory import collectors

    now_epoch = int(datetime.now(timezone.utc).timestamp()) - 20
    for count_key in ("open_service", "open_source"):
        payload = {
            "state": "FRESH",
            "observed_at": now_epoch,
            "age_seconds": 20,
            "service_incidents": {
                "mode": "shadow", "ledger_status": "FRESH", "updated_at": now_epoch, "age_seconds": 20,
                "counts": {"open_service": 0, "open_source": 0, "events": 0, count_key: 10**400},
            },
        }
        monkeypatch.setattr(
            collectors,
            "_probe_http",
            lambda url, timeout=2.0, parse_json=True, _payload=payload: (200, _payload, None),
        )
        view_a = collectors._probe_service_liveness(
            "HawkUI-Fleet",
            "http://127.0.0.1:3000/api/service-health",
            role="设备与服务实时监控",
            enable_live_http=True,
        )
        view_b = collectors.collect_view_b_topology(tmp_path, enable_live_http=True)["service_health"]
        for env in (view_a, view_b):
            assert env["state"] == "ANOMALY"
            assert env["freshness"] == "FRESH"
            assert f"service_incidents.{count_key}=out_of_range" in env["note"]


def test_j01_amendment01_business_capped_service_incident_counts_fail_closed_in_both_views(monkeypatch, tmp_path: Path):
    """The fixed business boundary accepts 1,000,000 and rejects 1,000,001 in both views."""
    from world_observatory import collectors

    now_epoch = int(datetime.now(timezone.utc).timestamp()) - 20
    for count, expected_out_of_range in ((1_000_000, False), (1_000_001, True)):
        payload = {
            "state": "FRESH",
            "observed_at": now_epoch,
            "age_seconds": 20,
            "service_incidents": {
                "mode": "shadow", "ledger_status": "FRESH", "updated_at": now_epoch, "age_seconds": 20,
                "counts": {"open_service": count, "open_source": 0, "events": 0},
            },
        }

        def probe(url, timeout=2.0, parse_json=True, _payload=payload):
            if url.endswith("/api/service-health"):
                return 200, _payload, None
            return 200, {"hosts": []}, None

        monkeypatch.setattr(collectors, "_probe_http", probe)
        view_a = collectors._probe_service_liveness(
            "HawkUI-Fleet",
            "http://127.0.0.1:3000/api/service-health",
            role="设备与服务实时监控",
            enable_live_http=True,
        )
        view_b = collectors.collect_view_b_topology(tmp_path, enable_live_http=True)["service_health"]
        for env in (view_a, view_b):
            assert env["state"] == "ANOMALY"
            assert ("service_incidents.open_service=out_of_range" in env["note"]) is expected_out_of_range


def test_j01_amendment01_invalid_service_incident_counts_fail_closed_in_both_views(monkeypatch, tmp_path: Path):
    """Fractional, string, and boolean incident counts are invalid rather than silently becoming zero."""
    from world_observatory import collectors

    now_epoch = int(datetime.now(timezone.utc).timestamp()) - 20
    for count_key in ("open_service", "open_source"):
        for invalid_count in (0.5, "1", True):
            payload = {
                "state": "FRESH",
                "observed_at": now_epoch,
                "age_seconds": 20,
                "service_incidents": {
                    "mode": "shadow", "ledger_status": "FRESH", "updated_at": now_epoch, "age_seconds": 20,
                    "counts": {"open_service": 0, "open_source": 0, "events": 0, count_key: invalid_count},
                },
            }
            monkeypatch.setattr(
                collectors,
                "_probe_http",
                lambda url, timeout=2.0, parse_json=True, _payload=payload: (200, _payload, None),
            )
            view_a = collectors._probe_service_liveness(
                "HawkUI-Fleet",
                "http://127.0.0.1:3000/api/service-health",
                role="设备与服务实时监控",
                enable_live_http=True,
            )
            view_b = collectors.collect_view_b_topology(tmp_path, enable_live_http=True)["service_health"]
            for env in (view_a, view_b):
                assert env["state"] == "ANOMALY"
                assert env["freshness"] == "FRESH"
                assert f"service_incidents.{count_key}=invalid" in env["note"]


def test_j01_amendment01_view_a_does_not_echo_arbitrary_upstream_body(monkeypatch):
    """View A exposes the bounded degradation projection, never the entire upstream payload."""
    from world_observatory import collectors

    payload = {
        "state": "FRESH",
        "observed_at": int(datetime.now(timezone.utc).timestamp()) - 20,
        "age_seconds": 20,
        "shadow_coverage": {"state": "DEGRADED", "sampled_hosts": 5, "paired_hosts": 0},
        "internal_diagnostic_blob": "synthetic-private-marker",
    }
    monkeypatch.setattr(
        collectors,
        "_probe_http",
        lambda url, timeout=2.0, parse_json=True: (200, payload, None),
    )

    env = collectors._probe_service_liveness(
        "HawkUI-Fleet",
        "http://127.0.0.1:3000/api/service-health",
        role="设备与服务实时监控",
        enable_live_http=True,
    )

    assert "summary" not in env["data"]
    assert "synthetic-private-marker" not in json.dumps(env)
    assert env["data"]["degradation_summary"]["shadow_coverage"]["state"] == "DEGRADED"


def test_j01_amendment01_view_b_only_exposes_contracted_service_health_projection(monkeypatch, tmp_path: Path):
    """View B preserves contracted degradation facts without forwarding arbitrary source fields."""
    from world_observatory import collectors

    payload = {
        "state": "FRESH",
        "status": "DEGRADED",
        "observed_at": int(datetime.now(timezone.utc).timestamp()) - 20,
        "age_seconds": 20,
        "shadow_coverage": {
            "state": "DEGRADED",
            "counts": {"sampled_hosts": 5, "paired_hosts": 0, "source_reasons": {}, "pair_reasons": {"invalid_central_envelope": 5}},
        },
        "service_incidents": {
            "mode": "shadow", "ledger_status": "FRESH", "updated_at": int(datetime.now(timezone.utc).timestamp()) - 20,
            "age_seconds": 20, "counts": {"open_service": 1, "open_source": 0, "events": 0},
        },
        "internal_diagnostic_blob": "synthetic-private-marker",
        "endpoints": {"private-internal": {"status": "DEGRADED"}},
    }

    def probe(url, timeout=2.0, parse_json=True):
        if url.endswith("/api/service-health"):
            return 200, payload, None
        return 200, {"hosts": []}, None

    monkeypatch.setattr(collectors, "_probe_http", probe)
    env = collectors.collect_view_b_topology(tmp_path, enable_live_http=True)["service_health"]

    assert set(env["data"]) == {"http_status", "source_state", "source_status", "degradation_summary"}
    encoded = json.dumps(env)
    assert "synthetic-private-marker" not in encoded
    assert "private-internal" not in encoded
    assert env["data"]["source_state"] == "FRESH"
    assert env["data"]["source_status"] == "DEGRADED"
    summary = env["data"]["degradation_summary"]
    assert summary["shadow_coverage"]["counts"]["paired_hosts"] == 0
    assert summary["shadow_coverage"]["counts"]["pair_reasons"] == {"invalid_central_envelope": 5}
    assert summary["service_incidents"]["counts"]["open_service"] == 1


def test_j01_amendment01_sanitizes_nested_reason_error_mode_and_counts_in_both_views(monkeypatch, tmp_path: Path):
    """Only Fleet Ops reason codes and bounded counts may cross either consumer envelope."""
    from world_observatory import collectors

    payload = {
        "state": "FRESH",
        "observed_at": int(datetime.now(timezone.utc).timestamp()) - 20,
        "age_seconds": 20,
        "ok": False,
        "error": "error-private-marker",
        "shadow_coverage": {
            "state": "DEGRADED",
            "reason": "reason-private-marker",
            "counts": {
                "sampled_hosts": 10**400,
                "paired_hosts": -1,
                "source_reasons": {},
                "pair_reasons": {
                    "invalid_central_envelope": 5,
                    "pair-private-marker": 9,
                    "invalid_a_envelope": 10**400,
                },
            },
        },
        "service_incidents": {
            "mode": "mode-private-marker", "ledger_status": "FRESH",
            "updated_at": int(datetime.now(timezone.utc).timestamp()) - 20, "age_seconds": 20,
            "counts": {"open_service": 1, "open_source": 0, "events": 0},
        },
    }

    def probe(url, timeout=2.0, parse_json=True):
        if url.endswith("/api/service-health"):
            return 200, payload, None
        return 200, {"hosts": []}, None

    monkeypatch.setattr(collectors, "_probe_http", probe)
    view_a = collectors._probe_service_liveness(
        "HawkUI-Fleet",
        "http://127.0.0.1:3000/api/service-health",
        role="设备与服务实时监控",
        enable_live_http=True,
    )
    view_b = collectors.collect_view_b_topology(tmp_path, enable_live_http=True)["service_health"]
    for env in (view_a, view_b):
        encoded = json.dumps(env)
        for marker in ("error-private-marker", "reason-private-marker", "pair-private-marker", "mode-private-marker"):
            assert marker not in encoded
        assert "ok=false(error=UPSTREAM_REPORTED)" in env["note"]
        summary = env["data"]["degradation_summary"]
        shadow = summary["shadow_coverage"]
        assert shadow["reason"] is None
        assert shadow["unknown_reason_count"] == 1
        assert shadow["counts"] is None
        assert shadow["unknown_pair_reason_count"] == 2
        assert summary["service_incidents"]["mode"] == "UNKNOWN"


def test_j01_amendment01_non_finite_age_and_json_constants_fail_closed(monkeypatch, tmp_path: Path):
    """Non-finite age_seconds (Infinity/-Infinity/NaN) and non-standard JSON constants fail closed."""
    from world_observatory import collectors

    now_dt = datetime.now(timezone.utc)
    now_epoch = int(now_dt.timestamp()) - 15

    # 1. Direct evaluator calls with non-finite floats must never raise OverflowError/ValueError
    for bad_age in (float("inf"), float("-inf"), float("nan")):
        res = collectors._evaluate_fleet_service_health(
            {"state": "FRESH", "observed_at": now_epoch, "age_seconds": bad_age},
            now_dt=now_dt,
        )
        assert res["state"] == "ERROR"
        assert res["freshness"] == "UNKNOWN"
        assert res["age_seconds"] is None
        assert "age_seconds=non_finite" in res["degradation_summary"]["degradation_reasons"]

    # 2. Exercise real JSON parsing through a fake transport with no socket or request.
    raw_body = f'{{"state":"FRESH","observed_at":{now_epoch},"age_seconds":Infinity}}'.encode("utf-8")

    class _FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def read(self, limit):
            assert limit >= len(raw_body)
            return raw_body

    monkeypatch.setattr(collectors.urllib.request, "urlopen", lambda request, timeout: _FakeResponse())
    url = "http://127.0.0.1:3000/api/service-health"
    status, data, err = collectors._probe_http(url)
    assert status == 200
    assert data is None
    assert err and "Invalid JSON payload" in err

    view_a = collectors._probe_service_liveness(
        "HawkUI-Fleet",
        url,
        role="设备与服务实时监控",
        enable_live_http=True,
    )
    assert view_a["state"] == "ERROR"
    assert view_a["freshness"] == "UNKNOWN"
    assert view_a["age_seconds"] is None

    view_b = collectors.collect_view_b_topology(tmp_path, enable_live_http=True)["service_health"]
    assert view_b["state"] == "ERROR"
    assert view_b["freshness"] == "UNKNOWN"
    assert view_b["age_seconds"] is None


# --- item 86 (Creator 裁定 C): main 侧行为 ①②③④ 移植回归 ---


def test_graft_collab_engine_historical_sync_dup_and_agent_tolerance(tmp_path: Path):
    """① collab_engine：REPORT/FINDING、canonical_agent 容错、历史形态豁免、同步重名副本跳过。"""
    from world_observatory import collab_engine

    assert collab_engine.canonical_agent(["agy-track-b", "codex-track-a"]) == "agy-track-b,codex-track-a"
    assert collab_engine.canonical_agent(("grok",)) == "grok"
    assert collab_engine.canonical_agent(None) == "unknown"
    assert collab_engine.canonical_agent(3) == "unknown"
    assert "REPORT" in collab_engine.ALLOWED_TYPES and "FINDING" in collab_engine.ALLOWED_TYPES

    mb = tmp_path / "mailbox"
    chan = mb / "agy-to-codex"
    chan.mkdir(parents=True)
    # 2026-12-10 起必须严格合规：REPORT 为合法类型
    strict = _sample_msg("strict-001", "REPORT", "agy-track-b", "codex-track-a")
    strict["created_at"] = "2026-12-10T00:00:00Z"
    assert collab_engine.validate_envelope(strict) == []
    (chan / "strict-001.json").write_text(json.dumps(strict), encoding="utf-8")
    # 同日缺字段 → 不享受历史豁免，计 invalid
    bad = {"message_id": "bad-001", "created_at": "2026-12-10T00:00:01Z", "from": "agy", "to": "codex"}
    (chan / "bad-001.json").write_text(json.dumps(bad), encoding="utf-8")
    # 2026-12-09 缺字段 → 历史形态豁免，计 legacy 而非 invalid
    legacy = {"message_id": "legacy-001", "created_at": "2026-12-09T23:59:59Z", "type": "FINDING"}
    (chan / "legacy-001.json").write_text(json.dumps(legacy), encoding="utf-8")
    # 同步工具重名副本 "strict-001 2.json" 应跳过，不制造 duplicate_ids 假阳性
    (chan / "strict-001 2.json").write_text(json.dumps(strict), encoding="utf-8")

    res = collab_engine.scan_mailbox_roots([("mailbox", mb)])
    assert res["skipped_sync_duplicates"] == ["mailbox/agy-to-codex/strict-001 2.json"]
    assert res["skipped_dataless"] == []
    assert res["duplicate_ids"] == {}
    assert res["valid_messages"] == 2
    assert res["legacy_pre_alignment_messages"] == 1
    assert res["invalid_messages"] == 1
    assert res["state"] == "ANOMALY"


def test_graft_is_dataless_is_portable_to_non_darwin(monkeypatch, tmp_path: Path):
    """① is_dataless 在无 st_flags 的平台（Linux）不得抛 AttributeError。"""
    import os
    from world_observatory import collab_engine

    class _NoFlags:
        def __init__(self, real):
            self._real = real

        def __getattr__(self, name):
            if name == "st_flags":
                raise AttributeError(name)
            return getattr(self._real, name)

    target = tmp_path / "msg.json"
    target.write_text("{}", encoding="utf-8")
    real_stat = os.stat
    monkeypatch.setattr(collab_engine.os, "stat", lambda p, *a, **k: _NoFlags(real_stat(p)))
    assert collab_engine.is_dataless(target) is False


def test_graft_mailbox_scan_skips_cloud_placeholder_files(monkeypatch, tmp_path: Path):
    """① dataless 占位文件跳过并计入 skipped_dataless，不阻塞扫描。"""
    from world_observatory import collab_engine

    channel_dir = tmp_path / "mailbox" / "codex-to-agy"
    channel_dir.mkdir(parents=True)
    good = channel_dir / "good.json"
    good.write_text(json.dumps(_sample_msg("m-good", "STATUS", "codex-track-a", "agy-track-b")), encoding="utf-8")
    placeholder = channel_dir / "placeholder.json"
    placeholder.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(collab_engine, "is_dataless", lambda p: p == placeholder)

    result = collab_engine.scan_mailbox_roots([("genesis-collaboration/mailbox", tmp_path / "mailbox")])
    assert "genesis-collaboration/mailbox/codex-to-agy/placeholder.json" in result["skipped_dataless"]
    assert result["total_messages"] == 1
    assert result["valid_messages"] == 1


def test_graft_liveness_source_timestamp_freshness(monkeypatch):
    """② 无源时间戳 → freshness=UNKNOWN（不伪造 FRESH）；有源时间戳 → 真实 age 分类。"""
    from datetime import datetime, timedelta, timezone
    from world_observatory.collectors import _probe_service_liveness

    monkeypatch.setattr(
        "world_observatory.collectors._probe_http",
        lambda url, timeout=2.0, parse_json=True: (200, {"state": "ok"}, None),
    )
    env = _probe_service_liveness("svc", "http://127.0.0.1:9999/health", role="test", enable_live_http=True)
    assert env["state"] == "NORMAL"
    assert env["freshness"] == "UNKNOWN"
    assert env["age_seconds"] is None
    assert env["source_time_utc"] is None
    assert "未提供源时间戳" in (env.get("note") or "")

    old_ts = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    monkeypatch.setattr(
        "world_observatory.collectors._probe_http",
        lambda url, timeout=2.0, parse_json=True: (200, {"state": "ok", "ts": old_ts}, None),
    )
    env2 = _probe_service_liveness("svc", "http://127.0.0.1:9999/health", role="test", enable_live_http=True)
    assert env2["freshness"] == "STALE"
    assert env2["age_seconds"] and env2["age_seconds"] > 600
    assert env2["source_time_utc"] == old_ts


def test_graft_loopback_server_allows_explicit_tailnet_host(tmp_path: Path):
    """③ --allow-host/allow_hosts 显式放行 MagicDNS Host，默认仍拒非回环 Host。"""
    import threading
    import http.client

    genesis_root = tmp_path / "genesis"
    (genesis_root / "genesis-collaboration").mkdir(parents=True)
    tailnet_host = "unit-mac-03.starling-lungfish.ts.net"
    handler = make_handler(
        genesis_root,
        enable_live_http=False,
        allowed_hosts=[f"{tailnet_host}:18633"],
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/observatory/summary", headers={"Host": f"{tailnet_host}:18633"})
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 200, f"allowed tailnet Host rejected: {resp.status}"
        conn.close()

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/observatory/summary", headers={"Host": f"127.0.0.1:{port}"})
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 200
        conn.close()

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/observatory/summary", headers={"Host": f"{tailnet_host}:9999"})
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 421
        conn.close()
    finally:
        server.shutdown()
        server.server_close()


def test_graft_file_provenance_marks_dataless_cloud_placeholder(tmp_path: Path, monkeypatch):
    """④ file provenance：dataless 占位文件标记 ERROR，不阻塞读取。"""
    from world_observatory import provenance

    target = tmp_path / "placeholder.json"
    target.write_text("{}", encoding="utf-8")
    real_stat = Path.stat

    class _DatalessStat:
        def __init__(self, real):
            self._real = real
            self.st_flags = provenance.SF_DATALESS

        def __getattr__(self, name):
            return getattr(self._real, name)

    def fake_stat(self, *args, **kwargs):
        st = real_stat(self, *args, **kwargs)
        if self.name == "placeholder.json":
            return _DatalessStat(st)
        return st

    monkeypatch.setattr(Path, "stat", fake_stat)
    raw, meta = provenance.read_file_provenance(target, display_source="placeholder.json")
    assert raw is None
    assert meta["state"] == "ERROR"
    assert "dataless" in meta["note"]


def test_graft_static_asset_dataless_guard_returns_503(tmp_path: Path, monkeypatch):
    """③ 静态资产 dataless 守卫：占位文件不读取（避免阻塞），返回 503。"""
    import threading
    import http.client
    from world_observatory import server as server_module

    genesis_root = tmp_path / "genesis"
    (genesis_root / "genesis-collaboration").mkdir(parents=True)
    handler = make_handler(genesis_root, enable_live_http=False)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = srv.server_port
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    real_stat = Path.stat

    class _DatalessStat:
        def __init__(self, real):
            self._real = real
            self.st_flags = server_module.SF_DATALESS

        def __getattr__(self, name):
            return getattr(self._real, name)

    def fake_stat(self, *args, **kwargs):
        st = real_stat(self, *args, **kwargs)
        if self.name == "world.html":
            return _DatalessStat(st)
        return st

    try:
        monkeypatch.setattr(Path, "stat", fake_stat)
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/world.html", headers={"Host": f"127.0.0.1:{port}"})
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
        assert resp.status == 503
        assert b"not materialized locally" in body
    finally:
        monkeypatch.undo()
        srv.shutdown()
        srv.server_close()
