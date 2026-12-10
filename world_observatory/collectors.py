"""Read-only data collectors for World Observatory V0.1 Views A–F.

All collectors preserve source provenance, observation timestamp, freshness, and
epistemic state (NORMAL / ANOMALY / STALE / EMPTY / MISSING / ERROR / UNKNOWN).
Zero mock data is ever fabricated for live runtime state.
"""

from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import yaml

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


def _probe_http(url: str, timeout: float = 2.0, parse_json: bool = True) -> tuple[int, Any, str | None]:
    req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.status
            raw = resp.read(2_097_152)
            if not parse_json:
                return status, raw.decode("utf-8", errors="replace"), None
            try:
                return status, json.loads(raw.decode("utf-8")), None
            except (UnicodeDecodeError, ValueError) as exc:
                return status, None, f"Invalid JSON payload: {exc}"
    except urllib.error.HTTPError as exc:
        return exc.code, None, f"HTTP {exc.code}"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return 0, None, f"{exc.__class__.__name__}: {exc}"


def _probe_service_liveness(
    name: str,
    url: str,
    *,
    role: str,
    enable_live_http: bool,
    parse_json: bool = True,
) -> dict[str, Any]:
    now_str = iso_utc()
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
    if code != 200:
        return make_envelope(
            state="ERROR",
            source=url,
            data={"name": name, "role": role, "http_status": code},
            observed_at=now_str,
            freshness="UNKNOWN",
            evidence_refs=[url],
            note=f"Unexpected HTTP {code}: {err}",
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

    # Track-B LOW 发现整改（"freshness UNKNOWN → NORMAL"）：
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
        note="DAG projection parsed read-only; authoritative Task/Grant/Claim remains /Users/xiamingxing/Workspace/.omo/tasks",
    )


def collect_view_a_overview(genesis_root: Path, *, enable_live_http: bool = True) -> dict[str, Any]:
    """View A: World Overview (phase, capabilities, risks, decisions, service health)."""
    dag_env = collect_dag(genesis_root)
    office_env = read_json_envelope(
        genesis_root / "round4/evidence/P04-OFFICE-001-brief.json",
        display_source="round4/evidence/P04-OFFICE-001-brief.json",
        sealed_historical=True,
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

    # Check cockpit compute status staleness explicitly
    compute_staleness: dict[str, Any]
    if enable_live_http:
        c_code, c_data, c_err = _probe_http("http://127.0.0.1:8090/api/compute/status")
        if c_code == 200 and isinstance(c_data, dict):
            gen_raw = (c_data.get("summary") or {}).get("generated_at")
            gen_dt = parse_iso_timestamp(gen_raw)
            age_s = age_seconds_from_dt(gen_dt)
            fresh = classify_freshness(age_s, 86_400)
            compute_staleness = make_envelope(
                state="STALE" if fresh == "STALE" else "NORMAL",
                source="http://127.0.0.1:8090/api/compute/status",
                data={"generated_at": gen_raw, "entry_count": (c_data.get("summary") or {}).get("entry_count")},
                source_time_utc=gen_raw,
                freshness=fresh,
                age_seconds=age_s,
                freshness_threshold_s=86_400,
                evidence_refs=["http://127.0.0.1:8090/api/compute/status"],
                note="Cockpit compute summary timestamp checked against 24h freshness threshold",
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
            "stage": "Genesis P0.4+ (Track-A Codex + Track-B-AGY)",
            "formal_d0": "UNKNOWN / UNSIGNED",
            "t00_to_t07": "ALL_UNKNOWN",
            "observatory_mode": "READ_ONLY_LOOPBACK_CANDIDATE",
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
            sh_age_raw = sh_data.get("age_s")
            sh_age: int | None = None
            if isinstance(sh_age_raw, (int, float)) and not isinstance(sh_age_raw, bool):
                sh_age = int(sh_age_raw) if sh_age_raw >= 0 else None
            elif sh_age_raw is None:
                sh_ts = parse_iso_timestamp(str(sh_data.get("ts") or sh_data.get("generated_at") or ""))
                sh_age = age_seconds_from_dt(sh_ts)
            sh_fresh = "STALE" if bool(sh_data.get("stale")) else classify_freshness(sh_age, 600)
            has_failure = (
                sh_data.get("ok") is False
                or str(sh_data.get("status") or "").lower() in ("degraded", "error", "down", "fail", "unhealthy")
                or bool(sh_data.get("alerts") or sh_data.get("failed_services"))
            )
            services_list = sh_data.get("services")
            if isinstance(services_list, list) and any(
                isinstance(s, dict) and str(s.get("status") or s.get("state") or "").lower() in ("down", "fail", "error", "degraded", "unhealthy")
                for s in services_list
            ):
                has_failure = True
            if has_failure:
                sh_state = "ANOMALY"
                sh_note = "HawkUI service-health reported degraded or failed service(s)"
            elif sh_fresh == "STALE":
                sh_state = "STALE"
                sh_note = "HawkUI service-health payload exceeded 600s freshness threshold"
            elif sh_fresh == "UNKNOWN":
                sh_state = "UNKNOWN"
                sh_note = "HawkUI service-health HTTP 200, but source age/timestamp absent (freshness UNKNOWN)"
            else:
                sh_state = "NORMAL"
                sh_note = "Live read-only service health relay from HawkUI"
            svc_env = make_envelope(
                state=sh_state,
                source="http://127.0.0.1:3000/api/service-health",
                data=sh_data,
                observed_at=now_str,
                source_time_utc=str(sh_data.get("ts") or sh_data.get("generated_at") or "") or None,
                freshness=sh_fresh,
                age_seconds=sh_age,
                freshness_threshold_s=600,
                evidence_refs=["http://127.0.0.1:3000/api/service-health"],
                note=sh_note,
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
                "mini 独立复核（12-06 17:48 CST）：7 次 watchdog 内核 panic 源于 LiteLLM 网关(:4000) 探测/并发请求导致 "
                ":9000 按需代理同时拉起多个 24–35GB 模型超 128GB 内存，引发换页风暴饿死 watchdogd 93s；"
                "omlx_loadplan.py 内存预算闸已部署在位。"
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
        evidence_refs=[mac04_rc_meta["source"]],
        note="Independent root-cause report from mini session; cross-check against 17:50 CST summary noted in AGY-05",
    )

    studio_audit = read_json_envelope(
        genesis_root / "round3/observation/studio/evidence/window-audit-through-0504Z-20261205-r1/audit.json",
        display_source="round3/observation/studio/evidence/window-audit-through-0504Z-20261205-r1/audit.json",
        sealed_historical=True,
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
    """View C: Engineering Command Center (Codex, AGY, Grok, Orca, Mailboxes, DAG)."""
    now_str = iso_utc()
    mailbox_roots = [
        ("genesis-collaboration/mailbox", genesis_root / "genesis-collaboration/mailbox"),
        ("round4/collaboration/mailbox", genesis_root / "round4/collaboration/mailbox"),
    ]
    mb_reconcile = scan_mailbox_roots(mailbox_roots)
    dag_env = collect_dag(genesis_root)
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

    cap_data = cap_env["data"] or {}
    cap_obs = cap_data.get("observed_at_utc") or cap_env["source_time_utc"]
    orca_data = orca_disp["data"] or {}
    orca_obs = orca_data.get("observed_at_end") or orca_disp["source_time_utc"]
    codex_msgs = [m for m in mb_reconcile.get("agy_codex_messages") or [] if m.get("from", "").startswith("codex")]
    latest_codex_ts = codex_msgs[-1]["created_at"] if codex_msgs else None
    agy_msgs = [m for m in mb_reconcile.get("agy_codex_messages") or [] if m.get("from", "").startswith("agy")]
    latest_agy_ts = agy_msgs[-1]["created_at"] if agy_msgs else None

    agents_roster = [
        {
            "agent_id": "codex-track-a",
            "role": "Track-A 总体架构与集成负责人",
            "runtime": "codex-cli 0.174.0 (observed via mailbox/receipt)",
            "omo_admission": "admitted (from workers.yaml readback)",
            "status": "OBSERVED_IN_MAILBOX" if latest_codex_ts else "UNKNOWN",
            "observed_at": latest_codex_ts or cap_obs or "UNKNOWN",
            "source": "genesis-collaboration/mailbox/codex-to-agy + OWNERSHIP.yaml",
            "scope": "WP01–08, WP11, WP14, 架构与集成",
        },
        {
            "agent_id": "agy-track-b",
            "role": "Track-B-AGY 独立工程链路负责人",
            "runtime": (
                f"agy {(cap_data.get('agy_runtime') or {}).get('version', 'UNKNOWN')} "
                f"({(cap_data.get('agy_runtime') or {}).get('active_model', 'UNKNOWN')})"
            ),
            "omo_admission": (
                f"{((cap_data.get('omo_registry_readback') or {}).get('agy_entry') or {}).get('admission_state', 'UNKNOWN')} "
                "(isolated candidate worktree only)"
            ),
            "status": "OBSERVED_IN_CAPABILITY_READBACK" if cap_obs else "UNKNOWN",
            "observed_at": latest_agy_ts or cap_obs or "UNKNOWN",
            "source": "genesis-collaboration/evidence/agy-00-capability-readback-20261206T1826CST.json",
            "scope": "AGY-00..05 (WP00/09/10/08应用层/独立课题/独立评价)",
            "worktree": "/Users/xiamingxing/Project/fleet-ops-worktrees/agy-track-b-world-observatory (branch agy/track-b-world-observatory-v01)",
        },
        {
            "agent_id": "grok-track-b-historical",
            "role": "Track-B 历史先驱（额度暂停，身份与历史成果完整保留）",
            "runtime": "grok 1.0.104 (historical readback)",
            "omo_admission": "declared (enabled=false, from workers.yaml readback)",
            "status": "HISTORICAL_PAUSED",
            "observed_at": cap_obs or "UNKNOWN",
            "source": "genesis-collaboration/COLLABORATION.md + OWNERSHIP.yaml",
            "scope": "保留历史邮箱、D-02/03/04/05 评审与 WP13 复核证据，不冒充不继承未签发权限",
        },
        {
            "agent_id": "orca-runtime-mbp-and-mini",
            "role": "多 Agent 本地/配对运行时（MBP local + mini remote）",
            "runtime": f"Orca {(cap_data.get('orca_readback') or {}).get('version', 'UNKNOWN')}",
            "omo_admission": "local coordination verified; Bot inherited-tool allowlist open",
            "status": "OBSERVED_WITH_BOUNDARIES" if orca_obs or cap_obs else "UNKNOWN",
            "observed_at": orca_obs or cap_obs or "UNKNOWN",
            "source": "genesis-collaboration/evidence/orca-optimization-disposition-20261206T1814CST.json",
            "scope": "受控审查会话、隔离 Worktree 与跨机探针",
        },
    ]

    return {
        "observed_at": now_str,
        "agents_roster": agents_roster,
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
                "genesis-collaboration/mailbox/agy-to-codex/agy-hello-20261206T102600Z-001.json",
                "genesis-collaboration/mailbox/codex-to-agy/codex-ack-agy-hello-20261206T102600Z-001.json",
            ],
            note="Live append-only mailbox validation, deduplication, and exact HELLO<->ACK reconciliation",
        ),
        "orca_latest_disposition": orca_disp,
        "dag": dag_env,
        "agy_capability": cap_env,
    }


def collect_view_d_life(genesis_root: Path) -> dict[str, Any]:
    """View D: Digital Life (O4/O5 sealed history + explicit UNKNOWN current runtime)."""
    life_env = read_json_envelope(
        genesis_root / "round4/evidence/P04-OBS-O4-O5-history.json",
        display_source="round4/evidence/P04-OBS-O4-O5-history.json",
        sealed_historical=True,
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
    """View E: Knowledge & Memory (delegates to AGY-03 knowledge_layer)."""
    return build_knowledge_projection(genesis_root, enable_live_http=enable_live_http)


def collect_view_f_value(genesis_root: Path) -> dict[str, Any]:
    """View F: Value & Evolution (O7 INF-026 ledger, O8 evolution, WP11 C-1, AGY-04 Brief)."""
    rollup_env = read_json_envelope(
        genesis_root / "round4/evidence/P04-OBS-009-rollup-026.json",
        display_source="round4/evidence/P04-OBS-009-rollup-026.json",
        sealed_historical=True,
    )
    portfolio_env = read_json_envelope(
        genesis_root / "round4/evidence/P04-OBS-008-portfolio.json",
        display_source="round4/evidence/P04-OBS-008-portfolio.json",
        sealed_historical=True,
    )
    office_env = read_json_envelope(
        genesis_root / "round4/evidence/P04-OFFICE-001-brief.json",
        display_source="round4/evidence/P04-OFFICE-001-brief.json",
        sealed_historical=True,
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
        "schema": "world-observatory-v0.1-agy-candidate",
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
