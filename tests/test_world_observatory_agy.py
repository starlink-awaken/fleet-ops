"""Comprehensive unit & integration tests for World Observatory V0.1 (Track-B-AGY).

Covers AGY-01 (server, security headers, 6 views), AGY-02 (cross-agent mailbox protocol,
dedup, HELLO/ACK matching, crash recovery), AGY-03 (ABI preflight & knowledge layer),
and AGY-04 (creator decision brief & thought capture).
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from world_observatory.collab_engine import (
    append_message_exclusive,
    assert_safe_write_destination,
    scan_mailbox_roots,
    validate_envelope,
)
from world_observatory.collectors import (
    _probe_http,
    collect_view_b_topology,
    collect_view_c_command,
)
from world_observatory.decision_brief import (
    build_creator_decision_brief,
    capture_thought_note,
    render_brief_markdown,
)
from world_observatory.knowledge_layer import _http_get_json, build_knowledge_projection, search_kos_readonly
from world_observatory.preflight import run_preflight
from world_observatory.provenance import classify_freshness, read_file_provenance, read_json_envelope
from world_observatory.server import make_handler

# —— Genesis 根解析：环境变量可覆盖，默认本机真仓 ——
# 旧实现把真仓绝对路径写死在本文件里 ⇒ CI runner(ubuntu-latest)上没有该路径。
# 现改为可覆盖：
#   FLEET_OPS_GENESIS_ROOT=<dir>  指向任意 Genesis 根（指向不存在的路径 ⇒ 强制
#   走"真仓不可达"分支，仓内确定性路径照跑）;
#   未设置 ⇒ 用本机真仓默认路径（真仓对照用例照旧在有真仓的机器上跑）。
GENESIS_ROOT_ENV = "FLEET_OPS_GENESIS_ROOT"
DEFAULT_GENESIS_ROOT = "/Users/xiamingxing/Documents/@WorldGenesis/world-genesis-v1.0"
REAL_GENESIS_ROOT = Path(os.environ.get(GENESIS_ROOT_ENV) or DEFAULT_GENESIS_ROOT)


def _server_genesis_root(tmp_path: Path) -> Path:
    """服务端用例的确定性输入。

    默认恒用 pytest 的 tmp_path 沙箱（空 genesis 根）——同一份断言在任何机器上
    跑同一份输入（本地与 CI 一致，不依赖"这台机器恰好有真仓"）;
    只有**显式**设了 FLEET_OPS_GENESIS_ROOT 且该目录存在时，才切到真仓做对照
    （非默认；用于本地人工对拍）。
    """
    if os.environ.get(GENESIS_ROOT_ENV) and REAL_GENESIS_ROOT.is_dir():
        return REAL_GENESIS_ROOT
    return tmp_path


# --- 1. Provenance & Epistemic Semantics ---

def test_freshness_never_coerces_unknown_to_stale():
    assert classify_freshness(None, 60) == "UNKNOWN"
    assert classify_freshness(120, None) == "UNKNOWN"
    assert classify_freshness(-10, 60) == "UNKNOWN"
    assert classify_freshness(30, 60) == "FRESH"
    assert classify_freshness(61, 60) == "STALE"
    assert classify_freshness(999999, 60, sealed_historical=True) == "SEALED_HISTORICAL"


def test_file_provenance_distinguishes_missing_empty_error_normal(tmp_path: Path):
    # MISSING
    env_missing = read_json_envelope(tmp_path / "absent.json")
    assert env_missing["state"] == "MISSING"
    assert env_missing["data"] is None

    # EMPTY
    empty_file = tmp_path / "empty.json"
    empty_file.write_text("{}", encoding="utf-8")
    env_empty = read_json_envelope(empty_file)
    assert env_empty["state"] == "EMPTY"

    # ERROR: invalid JSON
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not-json", encoding="utf-8")
    env_bad = read_json_envelope(bad_json)
    assert env_bad["state"] == "ERROR"

    # ERROR: SHA-256 mismatch
    good = tmp_path / "good.json"
    good.write_text('{"ok":true}', encoding="utf-8")
    env_sha = read_json_envelope(good, expected_sha256="0" * 64)
    assert env_sha["state"] == "ERROR"

    # ERROR: symlink rejected
    link = tmp_path / "link.json"
    link.symlink_to(good)
    raw, meta = read_file_provenance(link)
    assert raw is None
    assert meta["state"] == "ERROR"

    # NORMAL with matching digest
    digest = hashlib.sha256(good.read_bytes()).hexdigest()
    env_ok = read_json_envelope(good, expected_sha256=digest, sealed_historical=True)
    assert env_ok["state"] == "NORMAL"
    assert env_ok["freshness"] == "SEALED_HISTORICAL"


# --- 2. AGY-03 Preflight Experience Application ---

def test_preflight_passes_on_valid_env_and_rejects_missing_module():
    ok = run_preflight()
    assert ok.experience_ref == "wg.p04.experience.r3-python-abi-preflight"
    assert ok.passed is True
    assert ok.missing_modules == []

    fail = run_preflight(required_modules=("json", "nonexistent_genesis_module_xyz"))
    assert fail.passed is False
    assert "nonexistent_genesis_module_xyz" in fail.missing_modules


# --- 3. AGY-02 Cross-Agent Mailbox Engine ---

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


def test_mailbox_validation_dedup_exclusive_append_and_hello_ack(tmp_path: Path):
    mb = tmp_path / "mailbox"
    hello = _sample_msg("agy-hello-001", "HELLO", "agy-track-b", "codex-track-a", requires_ack=True)
    ack = _sample_msg("codex-ack-001", "ACK", "codex-track-a", "agy-track-b", reply_to="agy-hello-001")
    spoof_ack = _sample_msg("grok-ack-spoof", "ACK", "grok", "agy-track-b", reply_to="agy-hello-001")

    assert validate_envelope(hello) == []
    p1 = append_message_exclusive(mb / "agy-to-codex", hello)
    assert p1.exists()
    # Exclusive create must block overwrite
    with pytest.raises(FileExistsError):
        append_message_exclusive(mb / "agy-to-codex", hello)

    append_message_exclusive(mb / "codex-to-agy", ack)
    append_message_exclusive(mb / "grok-to-codex", spoof_ack)

    res = scan_mailbox_roots([("test", mb)])
    assert res["state"] == "NORMAL"
    assert res["total_messages"] == 3
    assert res["invalid_messages"] == 0
    assert res["duplicate_ids"] == {}
    assert len(res["handshakes"]) == 1
    # Only the genuine codex-track-a ACK counts, not the spoofed grok ACK
    assert res["handshakes"][0]["ack_count"] == 1
    assert res["handshakes"][0]["verified_unique_ack"] is True
    assert res["pending_acks"] == []


def test_is_dataless_is_portable_to_non_darwin(monkeypatch, tmp_path: Path):
    """⚠⚠⚥ `st_flags` 是 macOS 独有 ⇒⇒ 非 macOS 上**不许**抛异常(台账 §0.75)。

    实测事故(2026-12-11, CI ubuntu-latest): 27 个 pytest 风格用例真跑起来后,
    `collab_engine.is_dataless` 里的 `os.stat(path).st_flags` 立刻炸红
    (`AttributeError: 'os.stat_result' object has no attribute 'st_flags'`)
    ⇒⇒ 而 `except OSError` 抓不到 AttributeError ⇒⇒ Linux 上每次扫信箱都崩。

    ⇒ 本用例用「一个没有 st_flags 的 stat 结果」在**任何**平台复现那个形态
      ⇒⇒ 断言: 不抛异常, 且判定为「不是 dataless」(Linux 本来就没有这种占位符)。
    """
    from world_observatory import collab_engine

    class _NoFlags:
        """模拟 Linux 的 os.stat_result: 没有 st_flags 属性。"""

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


@pytest.mark.skipif(
    not REAL_GENESIS_ROOT.exists(),
    reason=(
        f"真仓对照未启用：{REAL_GENESIS_ROOT} 不存在"
        f"（可用 {GENESIS_ROOT_ENV}=<Genesis 根> 显式指定；未设置时按真仓默认路径查找）"
    ),
)
def test_real_genesis_mailbox_reconciliation_and_fresh_process_recovery():
    roots = [
        ("genesis-collaboration/mailbox", REAL_GENESIS_ROOT / "genesis-collaboration/mailbox"),
        ("round4/collaboration/mailbox", REAL_GENESIS_ROOT / "round4/collaboration/mailbox"),
    ]
    r1 = scan_mailbox_roots(roots)
    # 2026-12-10 整改：协议对齐前的历史消息（缺后加必填字段、旧类型、宽松字段）已归入
    # legacy_pre_alignment，不再算 invalid。剩余无效消息必须**全部**是"缺必填字段"类——
    # 出现 JSON 解析失败、类型冲突等结构性坏数据时本断言会失败。
    assert all(
        all(e.startswith("Missing required field:") for e in d["errors"])
        for d in r1["invalid_details"]
    ), f"存在非缺字段类的无效消息: {[d for d in r1['invalid_details'] if not all(e.startswith('Missing required field:') for e in d['errors'])][:2]}"
    assert r1["duplicate_ids"] == {}
    # Verify real AGY <-> Codex handshake is verified with unique ACK
    agy_handshakes = [h for h in r1["handshakes"] if h["pair"] == "agy<->codex"]
    assert len(agy_handshakes) >= 1
    assert all(h["verified_unique_ack"] for h in agy_handshakes)
    # legacy 数量随历史消息累积而增长，断言下界而非固定值（硬编码 2 会随协作推进而过期）。
    assert r1["legacy_pre_alignment_messages"] >= 2

    # Crash/restart recovery check: fresh Python process must produce identical corpus SHA-256
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "world_observatory.collab_engine",
            "reconcile",
            "--genesis-root",
            str(REAL_GENESIS_ROOT),
            "--include-round4",
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        # 不设 check=True：有无效消息时 CLI 以非零退出（state=ANOMALY 是真实告警），
        # 但本测试只验证「新进程对账结果与首次一致」（崩溃/重启后状态可复现），
        # 不是验证「无异常」。异常存在与否由上面的 invalid 分类断言负责。
    )
    assert proc.stdout.strip(), f"CLI 未产出结果: {proc.stderr[:300]}"
    r2 = json.loads(proc.stdout)
    assert r2["corpus_sha256"] == r1["corpus_sha256"], "重启后对账结果不一致"
    assert r2["total_messages"] == r1["total_messages"]


# --- 4. AGY-03 Knowledge & Memory Layer ---

def test_knowledge_layer_offline_honesty_and_empty_search(tmp_path: Path):
    empty_q = search_kos_readonly("   ")
    assert empty_q["state"] == "EMPTY"

    proj = build_knowledge_projection(tmp_path, enable_live_http=False)
    assert proj["live_interfaces"]["kos"]["state"] == "UNKNOWN"
    assert proj["live_interfaces"]["agora_bos_memory"]["state"] == "UNKNOWN"
    assert proj["applied_experience_demo"]["passed"] is True
    assert len(proj["knowledge_assets"]) == 3
    assert any(a["lifecycle_state"] == "WITHDRAWN" for a in proj["knowledge_assets"])


# --- 5. AGY-04 Creator Decision Brief & Thought Capture ---

def test_decision_brief_and_thought_capture(tmp_path: Path):
    brief = build_creator_decision_brief(tmp_path)
    assert brief["adoption_status"] == "PENDING_CREATOR_ADOPTION"
    assert brief["decision_count"] >= 5
    md = render_brief_markdown(brief)
    assert "创造者工程态势与决策简报" in md
    assert "DEC-D0-WINDOW" in md

    store = tmp_path / "ideas.jsonl"
    entry = capture_thought_note(
        store,
        title="Test research hypothesis",
        body="Measure net efficiency of Track-A + Track-B-AGY parallel worktrees.",
        allowed_root=tmp_path,
        tags=["D-05", "AGY-04"],
        evidence_refs=["genesis-collaboration/status/collaboration-acceptance.md"],
    )
    assert entry["status"] == "CAPTURED_LOCAL_DRAFT"
    lines = store.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["title"] == "Test research hypothesis"


# --- 6. AGY-01 Loopback Server Security & End-to-End Routes ---

def test_loopback_server_security_and_all_six_views(tmp_path: Path):
    genesis_root = _server_genesis_root(tmp_path)
    handler = make_handler(genesis_root, enable_live_http=False)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # 1. Static HTML + security headers
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/world.html", headers={"Host": f"127.0.0.1:{port}"})
        resp = conn.getresponse()
        body = resp.read().decode("utf-8")
        assert resp.status == 200
        assert resp.getheader("Cache-Control") == "no-store"
        assert resp.getheader("X-Content-Type-Options") == "nosniff"
        assert "default-src 'self'" in (resp.getheader("Content-Security-Policy") or "")
        assert "世界观察台 V0.1" in body
        conn.close()

        # 2. All 6 view APIs + full + search
        for route in (
            "/api/observatory/summary",
            "/api/observatory/topology",
            "/api/observatory/command",
            "/api/observatory/life",
            "/api/observatory/knowledge",
            "/api/observatory/knowledge/search?q=genesis",
            "/api/observatory/value",
            "/api/observatory/full",
        ):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", route, headers={"Host": f"127.0.0.1:{port}"})
            resp = conn.getresponse()
            data = json.loads(resp.read().decode("utf-8"))
            assert resp.status == 200, f"Route {route} failed"
            assert isinstance(data, dict)
            conn.close()

        # 3. Write methods MUST return 405
        for method in ("POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request(method, "/api/observatory/summary", headers={"Host": f"127.0.0.1:{port}"})
            resp = conn.getresponse()
            resp.read()
            assert resp.status == 405, f"Method {method} was not rejected"
            conn.close()

        # 4. Invalid Host MUST return 421
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/observatory/summary", headers={"Host": "evil.example:9999"})
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 421
        conn.close()

        # 5. Unexpected query string on non-search endpoint MUST return 404
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/observatory/summary?inject=1", headers={"Host": f"127.0.0.1:{port}"})
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 404
        conn.close()
    finally:
        server.shutdown()
        server.server_close()


def test_loopback_server_allows_explicit_tailnet_host(tmp_path: Path):
    """Tailscale Serve 以 MagicDNS 名回写 Host 时必须被放行, 且不放宽其他 Host。"""
    genesis_root = _server_genesis_root(tmp_path)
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
        # 1. 显式放行的 MagicDNS Host 必须通过
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request(
            "GET",
            "/api/observatory/summary",
            headers={"Host": f"{tailnet_host}:18633"},
        )
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 200, f"Allowed tailnet Host was rejected: {resp.status}"
        conn.close()

        # 2. 回环 Host 仍然放行
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/observatory/summary", headers={"Host": f"127.0.0.1:{port}"})
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 200
        conn.close()

        # 3. 未在白名单内的其他 Host 仍然必须被拒
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request(
            "GET",
            "/api/observatory/summary",
            headers={"Host": f"{tailnet_host}:9999"},
        )
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 421
        conn.close()

        # 4. 写方法在任何 Host 下都不得放行
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request(
            "POST",
            "/api/observatory/summary",
            headers={"Host": f"{tailnet_host}:18633"},
        )
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 405
        conn.close()
    finally:
        server.shutdown()
        server.server_close()


# --- 7. Regression Tests for Codex Independent Review Findings (R1 -> R2) ---

def test_malformed_json_http_200_maps_to_error_not_missing():
    """Codex Finding #2: malformed JSON on HTTP 200 must keep status=200 (ERROR), never status=0 (MISSING)."""
    from http.server import BaseHTTPRequestHandler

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
        code1, data1, err1 = _probe_http(f"http://127.0.0.1:{port}/bad")
        assert code1 == 200 and data1 is None and err1 and "Invalid JSON" in err1

        code2, data2, err2 = _http_get_json(f"http://127.0.0.1:{port}/bad")
        assert code2 == 200 and data2 is None and err2 and "Invalid JSON" in err2

        env = search_kos_readonly("genesis", kos_base_url=f"http://127.0.0.1:{port}")
        assert env["state"] == "ERROR"
    finally:
        srv.shutdown()
        srv.server_close()


def test_view_b_derives_stale_unknown_and_anomaly_from_payload_and_age(monkeypatch, tmp_path: Path):
    """Codex Finding #3: age_s > 600 -> STALE, absent age -> UNKNOWN, degraded service -> ANOMALY."""
    def fake_probe(url, timeout=2.0, parse_json=True):
        if url.endswith("/api/overview"):
            return 200, {"stale": False, "age_s": 900, "hosts": {"h1": {"id": "h1", "state": "up"}}}, None
        if url.endswith("/api/service-health"):
            return 200, {"age_s": 10, "services": [{"name": "svc1", "status": "down"}]}, None
        return 0, None, "unused"

    monkeypatch.setattr("world_observatory.collectors._probe_http", fake_probe)
    res = collect_view_b_topology(tmp_path, enable_live_http=True)
    assert res["fleet_overview"]["state"] == "STALE"
    assert res["fleet_overview"]["freshness"] == "STALE"
    assert res["service_health"]["state"] == "ANOMALY"

    # Absent age_s & ts -> UNKNOWN (never coerced to FRESH)
    def fake_probe_no_age(url, timeout=2.0, parse_json=True):
        if url.endswith("/api/overview"):
            return 200, {"stale": False, "hosts": {"h1": {"id": "h1", "state": "up"}}}, None
        if url.endswith("/api/service-health"):
            return 200, {"status": "ok"}, None
        return 0, None, "unused"

    monkeypatch.setattr("world_observatory.collectors._probe_http", fake_probe_no_age)
    res2 = collect_view_b_topology(tmp_path, enable_live_http=True)
    assert res2["fleet_overview"]["state"] == "UNKNOWN"
    assert res2["fleet_overview"]["freshness"] == "UNKNOWN"
    assert res2["service_health"]["state"] == "UNKNOWN"


def test_write_helpers_reject_protected_core_paths(tmp_path: Path):
    """Codex Finding #4: helpers must refuse writes into .omo, LIFEOS, omostation, sqlite, or outside allowed_root."""
    with pytest.raises(PermissionError):
        assert_safe_write_destination(tmp_path / ".omo" / "tasks" / "x.json")
    with pytest.raises(PermissionError):
        assert_safe_write_destination(tmp_path / "LIFEOS" / "MEMORY" / "x.jsonl")
    with pytest.raises(PermissionError):
        assert_safe_write_destination(tmp_path / "kos-index.sqlite")
    with pytest.raises(PermissionError):
        capture_thought_note(
            tmp_path / "outside.jsonl",
            title="t",
            body="b",
            allowed_root=tmp_path / "sandbox_only",
        )


def test_view_c_agent_roster_has_explicit_provenance_no_hardcoded_active(tmp_path: Path):
    """Codex Finding #5: every roster entry must carry source + observed_at and fall back to UNKNOWN if unread."""
    res = collect_view_c_command(tmp_path)
    for agent in res["agents_roster"]:
        assert "source" in agent and agent["source"]
        assert "observed_at" in agent and agent["observed_at"]
        assert agent["status"] != "ACTIVE"
        if agent["agent_id"] in ("codex-track-a", "agy-track-b"):
            assert agent["status"] == "UNKNOWN"


def test_negative_age_and_future_timestamp_yield_unknown(monkeypatch, tmp_path: Path):
    """Codex R2 finding: negative age_s or future timestamps must classify as UNKNOWN, never FRESH."""
    from datetime import datetime, timedelta, timezone
    from world_observatory.provenance import age_seconds_from_dt

    future_dt = datetime.now(timezone.utc) + timedelta(hours=2)
    assert age_seconds_from_dt(future_dt) is None

    def fake_probe_negative(url, timeout=2.0, parse_json=True):
        if url.endswith("/api/overview"):
            return 200, {"stale": False, "age_s": -42, "hosts": {"h1": {"id": "h1", "state": "up"}}}, None
        if url.endswith("/api/service-health"):
            return 200, {"age_s": -5, "status": "ok"}, None
        return 0, None, "unused"

    monkeypatch.setattr("world_observatory.collectors._probe_http", fake_probe_negative)
    res = collect_view_b_topology(tmp_path, enable_live_http=True)
    assert res["fleet_overview"]["state"] == "UNKNOWN"
    assert res["fleet_overview"]["freshness"] == "UNKNOWN"
    assert res["service_health"]["state"] == "UNKNOWN"
    assert res["service_health"]["freshness"] == "UNKNOWN"


def test_mailbox_scan_skips_cloud_placeholder_files(monkeypatch, tmp_path: Path):
    """iCloud/云同步占位文件(dataless)读取会永久阻塞 ⇒ 扫描必须跳过而不是挂起。"""
    from world_observatory import collab_engine

    channel_dir = tmp_path / "mailbox" / "codex-to-agy"
    channel_dir.mkdir(parents=True)
    good = channel_dir / "good.json"
    good.write_text(
        json.dumps(
            {
                "message_id": "m-good",
                "protocol_version": "track-b-collab-v1",
                "from": "codex-track-i",
                "to": "agy-track-b",
                "type": "STATUS",
                "created_at": "2026-12-09T00:00:00+08:00",
            }
        ),
        encoding="utf-8",
    )
    placeholder = channel_dir / "placeholder.json"
    placeholder.write_text("{}", encoding="utf-8")

    # 标记该文件为 dataless 占位符。
    monkeypatch.setattr(collab_engine, "is_dataless", lambda p: p == placeholder)

    result = collab_engine.scan_mailbox_roots([("genesis-collaboration/mailbox", tmp_path / "mailbox")])

    assert "genesis-collaboration/mailbox/codex-to-agy/placeholder.json" in result["skipped_dataless"]
    assert result["total_messages"] == 1
    assert all("placeholder.json" not in m["path"] for m in result["messages"]) if isinstance(
        result.get("messages"), list
    ) else True


# --- 9. Track-A 独立评审 HIGH 发现整改回归 ---

def test_kos_base_url_rejects_non_loopback_hosts():
    """HIGH-1 整改：kos_base_url 只允许回环，非法值 fail-closed 不发请求。"""
    from world_observatory.knowledge_layer import search_kos_readonly, validate_kos_base_url

    assert validate_kos_base_url("http://127.0.0.1:8766") is None
    assert validate_kos_base_url("http://localhost:8766") is None

    for bad in (
        "http://example.com:8766",
        "http://169.254.169.254",          # 云元数据端点
        "http://10.0.0.5:8766",
        "ftp://127.0.0.1:8766",            # 非 http(s)
        "",
    ):
        assert validate_kos_base_url(bad) is not None, f"应拒绝 {bad!r}"
        res = search_kos_readonly("q", kos_base_url=bad)
        assert res["state"] == "ERROR", f"非法基址 {bad!r} 必须 fail-closed"
        assert res["data"] is None


def test_capture_thought_note_requires_explicit_root(tmp_path: Path):
    """HIGH-2 整改：写入必须带显式沙箱根，不传即拒绝。"""
    from world_observatory.decision_brief import capture_thought_note

    # 不传 allowed_root → TypeError（关键字参数必填）
    with pytest.raises(TypeError):
        capture_thought_note(tmp_path / "x.jsonl", title="t", body="b")  # type: ignore[call-arg]

    # 传了但目标越界 → PermissionError
    with pytest.raises(PermissionError):
        capture_thought_note(
            tmp_path / "outside" / "x.jsonl",
            title="t",
            body="b",
            allowed_root=tmp_path / "sandbox",
        )

    # 合法路径 → 成功写入
    entry = capture_thought_note(
        tmp_path / "sandbox" / "ok.jsonl",
        title="t",
        body="b",
        allowed_root=tmp_path / "sandbox",
    )
    assert entry["status"] == "CAPTURED_LOCAL_DRAFT"


def test_liveness_without_source_timestamp_is_unknown_not_fresh(monkeypatch):
    """Track-B LOW 整改: 上游 200 但无源时间戳时, freshness 必须是 UNKNOWN, 不得伪造成 FRESH。"""
    from world_observatory.collectors import _probe_service_liveness

    def fake_probe(url, timeout=2.0, parse_json=True):
        return 200, {"state": "ok"}, None   # 无 ts/generated_at 等字段

    monkeypatch.setattr("world_observatory.collectors._probe_http", fake_probe)
    env = _probe_service_liveness("svc", "http://127.0.0.1:9999/health",
                                  role="test", enable_live_http=True)
    assert env["state"] == "NORMAL", "服务在响应, state 仍应正常"
    assert env["freshness"] == "UNKNOWN", "无源时间戳时新鲜度必须 UNKNOWN"
    assert env["age_seconds"] is None, "不得编造 age=0"
    assert env["source_time_utc"] is None, "不得把本地时间冒充源时间"
    assert "未提供源时间戳" in (env.get("note") or "")


def test_liveness_with_source_timestamp_uses_real_age(monkeypatch):
    """有源时间戳时应据其真实 age 分类, 而非固定 FRESH。"""
    from datetime import datetime, timedelta, timezone
    from world_observatory.collectors import _probe_service_liveness

    old_ts = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()

    def fake_probe(url, timeout=2.0, parse_json=True):
        return 200, {"state": "ok", "ts": old_ts}, None

    monkeypatch.setattr("world_observatory.collectors._probe_http", fake_probe)
    env = _probe_service_liveness("svc", "http://127.0.0.1:9999/health",
                                  role="test", enable_live_http=True)
    assert env["freshness"] == "STALE", "2 小时前的源时间超过 600s 阈值应判 STALE"
    assert env["age_seconds"] and env["age_seconds"] > 600
    assert env["source_time_utc"] == old_ts
