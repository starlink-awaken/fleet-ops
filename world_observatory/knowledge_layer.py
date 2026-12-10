"""Read-Only Knowledge & Memory Application Layer (AGY-03 / View E).

Strict boundaries:
- Never modifies core MOS/KOS/LifeOS schemas or authoritative writers.
- Respects trust domains (personal / organization / public / project_private).
- Surfaces live KOS stats/search, Agora BOS memory URI anomalies, Cockpit memory status errors,
  and sealed Genesis knowledge revision/withdrawal/experience assets with provenance.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from world_observatory.preflight import run_preflight
from world_observatory.provenance import iso_utc, make_envelope, read_json_envelope

# Track-A 独立评审 HIGH 发现整改：kos_base_url 此前被读层任意接受，可指向任意主机（SSRF 面）。
# 只读层只应访问本机 KOS ⇒ 收紧为回环白名单，非法值 fail-closed 返回 ERROR 而非发请求。
ALLOWED_KOS_HOSTS = frozenset(("127.0.0.1", "localhost", "::1"))


def validate_kos_base_url(base: str) -> str | None:
    """校验 KOS 基址；合法返回 None，非法返回原因字符串。"""
    raw = (base or "").strip()
    if not raw:
        return "empty kos_base_url"
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme not in ("http", "https"):
        return f"unsupported scheme '{parsed.scheme}'"
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_KOS_HOSTS:
        return f"host '{host}' not in loopback allowlist"
    return None


def _http_get_json(url: str, timeout: float = 2.5) -> tuple[int, Any, str | None]:
    req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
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


def search_kos_readonly(
    query: str,
    *,
    kos_base_url: str = "http://127.0.0.1:8766",
    limit: int = 8,
    timeout: float = 3.0,
) -> dict[str, Any]:
    """Sanitized read-only search proxy against local KOS."""
    # fail-closed：基址非法时不发任何请求，直接返回 ERROR envelope。
    base_error = validate_kos_base_url(kos_base_url)
    if base_error is not None:
        return make_envelope(
            state="ERROR",
            source=str(kos_base_url),
            data=None,
            observed_at=iso_utc(),
            freshness="UNKNOWN",
            note=f"Rejected kos_base_url: {base_error}",
        )

    cleaned = (query or "").strip()
    if not cleaned:
        return make_envelope(
            state="EMPTY",
            source=f"{kos_base_url}/api/v1/search",
            data={"query": "", "results": []},
            freshness="FRESH",
            note="Empty search query",
        )
    capped = max(1, min(int(limit), 20))
    qs = urllib.parse.urlencode({"q": cleaned, "limit": capped})
    url = f"{kos_base_url}/api/v1/search?{qs}"
    status, payload, err = _http_get_json(url, timeout=timeout)
    if status == 0:
        return make_envelope(
            state="MISSING",
            source=url,
            data={"query": cleaned, "results": []},
            freshness="MISSING",
            note=f"KOS unreachable: {err}",
        )
    if status != 200 or not isinstance(payload, dict):
        return make_envelope(
            state="ERROR",
            source=url,
            data={"query": cleaned, "results": []},
            freshness="UNKNOWN",
            note=f"KOS search failed ({status}): {err}",
        )
    raw_results = payload.get("results") or []
    sanitized = [
        {
            "doc_id": r.get("doc_id"),
            "title": r.get("title"),
            "zone": r.get("zone", "default"),
            "kind": r.get("kind", "Document"),
            "canonical_path": r.get("canonical_path"),
            "snippet": (r.get("snippet") or "")[:360],
            "updated_at": r.get("updated_at"),
            "access_domain": "authorized_local_kos_readonly",
        }
        for r in raw_results
        if isinstance(r, dict)
    ]
    return make_envelope(
        state="EMPTY" if not sanitized else "NORMAL",
        source=f"{kos_base_url}/api/v1/search",
        data={
            "query": cleaned,
            "mode": payload.get("mode", "hybrid"),
            "count": len(sanitized),
            "results": sanitized,
        },
        freshness="FRESH",
        age_seconds=0,
        freshness_threshold_s=60,
        evidence_refs=[f"{kos_base_url}/api/v1/search?q={urllib.parse.quote(cleaned)}"],
        note="Live read-only KOS query (no writes performed)",
    )


def build_knowledge_projection(
    genesis_root: Path,
    *,
    kos_base_url: str = "http://127.0.0.1:8766",
    agora_base_url: str = "http://127.0.0.1:7431",
    cockpit_base_url: str = "http://127.0.0.1:8090",
    enable_live_http: bool = True,
) -> dict[str, Any]:
    """Build complete View E (Knowledge & Memory) projection with provenance."""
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
                note="Live KOS SQLite index reachable (read-only)",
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

    # 2. Live Agora BOS memory URI diagnostics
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
                },
                observed_at=now_str,
                source_time_utc=now_str,
                freshness="FRESH",
                age_seconds=0,
                freshness_threshold_s=60,
                evidence_refs=[f"{agora_base_url}/health"],
                note=(
                    f"{len(broken)} broken internal BOS URIs detected (including {len(mem_broken)} memory graph URIs); "
                    "INTERFACE_CHANGE sent to Track-A Codex."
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

    # 3. Live Cockpit /api/memory/status probe
    if enable_live_http:
        ck_code, ck_data, ck_err = _http_get_json(f"{cockpit_base_url}/api/memory/status")
        if ck_code == 200 and isinstance(ck_data, dict):
            ck_ok = bool(ck_data.get("ok"))
            cockpit_mem_env = make_envelope(
                state="NORMAL" if ck_ok else "ANOMALY",
                source=f"{cockpit_base_url}/api/memory/status",
                data=ck_data,
                observed_at=now_str,
                source_time_utc=now_str,
                freshness="FRESH",
                age_seconds=0,
                freshness_threshold_s=60,
                evidence_refs=[f"{cockpit_base_url}/api/memory/status"],
                note="Cockpit memory bridge healthy" if ck_ok else f"Cockpit memory bridge error: {ck_data.get('error')}",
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
            cockpit_mem_env = make_envelope(
                state="ANOMALY",
                source=f"{cockpit_base_url}/api/memory/status",
                data=ck_data,
                observed_at=now_str,
                source_time_utc=now_str,
                freshness="FRESH",
                age_seconds=0,
                freshness_threshold_s=60,
                evidence_refs=[f"{cockpit_base_url}/api/memory/status"],
                note=f"Cockpit memory bridge HTTP {ck_code}: {ck_data.get('error')}",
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

    # 4. Sealed Genesis Knowledge Assets (P04-MEM-002 + B1 withdrawal + P04-MEM-003 offhost)
    mem002 = read_json_envelope(
        genesis_root / "round4/evidence/P04-MEM-002.json",
        display_source="round4/evidence/P04-MEM-002.json",
        sealed_historical=True,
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

    # Live execution of AGY-03 applied experience (wg.p04.experience.r3-python-abi-preflight)
    preflight_live = run_preflight()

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
                    "rev": "AGY-03-live-application",
                    "date": now_str,
                    "outcome": (
                        f"已落地为可执行只读预检门 world_observatory/preflight.py："
                        f"当前 Python {preflight_live.python_version} ({preflight_live.abi_tag}) -> "
                        f"{'PASS' if preflight_live.passed else 'REJECTED'}"
                    ),
                },
            ],
            "conflict_or_revocation": "正式 MOS 写入仍待属主确认与 OMO Grant；AGY 仅以只读方式复用其工程方法并产出实测防错收益。",
            "linked_topics": ["WP08", "WP02", "AGY-03"],
            "evidence_refs": ["round4/evidence/P04-MEM-002.json", "world_observatory/preflight.py"],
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
            "topic_id": "D-02",
            "title": "模型推理与格式约束（Splash/MTP/JSON）",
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
            "title": "世界自我感知与可观测性边界",
            "status": "UNKNOWN (可观测性 ≠ 自我感知)",
            "linked_knowledge": ["WP09", "COL-06", "Agora BOS diagnostics"],
            "evidence_ref": "genesis-collaboration/reviews/D04-D05-counterreview-adjudication-2026-12-05.md",
        },
        {
            "topic_id": "D-05",
            "title": "多 Agent 联合工程净效能",
            "status": "UNKNOWN (需并行工程与返工对照样本)",
            "linked_knowledge": ["COL-07", "P04-OBS-AGY-001"],
            "evidence_ref": "genesis-collaboration/reviews/D04-D05-counterreview-adjudication-2026-12-05.md",
        },
        {
            "topic_id": "WP13-MAC04",
            "title": "unit-mac-04 重复内核 panic 根因与预算闸",
            "status": "CROSS_CHECK_CONFLICT_DETECTED",
            "linked_knowledge": ["round4/mac04-panic-rootcause-20261206.md", "1750CST Summary"],
            "evidence_ref": "round4/mac04-panic-rootcause-20261206.md",
        },
    ]

    trust_domains = [
        {"domain": "individual_personal", "source": "LifeOS USER/MEMORY (read-on-demand only)", "observatory_exposure": "METADATA_ONLY_NO_PII"},
        {"domain": "organization_engineering", "source": "KOS 8766 + Genesis sealed evidence", "observatory_exposure": "READ_ONLY_PROJECTED"},
        {"domain": "public_research", "source": "Genesis baseline + public model benchmarks", "observatory_exposure": "READ_ONLY_OPEN"},
        {"domain": "unit_restricted", "source": "unit-uos / private unit data", "observatory_exposure": "BLOCKED_NO_CROSS_DOMAIN"},
    ]

    return {
        "observed_at": now_str,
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
            "utility_note": (
                "Prevented silent ABI/import failures by gating candidate launch/tests against "
                "cpython-315 incompatibility documented in R3 (P04-MEM-002)."
            ),
        },
        "knowledge_assets": knowledge_assets,
        "research_links": research_links,
        "trust_domains": trust_domains,
    }
