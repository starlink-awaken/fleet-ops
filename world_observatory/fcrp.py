"""FCRP 只读视图 collector（CFG-1A 集成候选）。

把 Genesis 仓库内已入库的联邦配置只读投影（FCRP）作为观察台新增只读视图消费。
严格只读：不读取任何生产配置正文、不发起网络请求、不摄入凭据、不写权威。

数据源：genesis-collaboration/evidence/track-i-federated-config-projection-readback-20261207T0007CST.json
契约：genesis-collaboration/contracts/track-b-tri-track-j01-j06-consumer-interface-matrix-20261206.json:54-68
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any

from world_observatory.provenance import make_envelope, read_file_provenance

# 已入库回执（只读源）；相对 genesis_root
READBACK_REL = "genesis-collaboration/evidence/track-i-federated-config-projection-readback-20261207T0007CST.json"
FCRP_IMPL_REL = "genesis-collaboration/agx-exec/fcrp-candidate/fcrp.py"
FRESHNESS_TTL_S = 86400  # 24h；候选默认，正式值须 Owner 按源 SLO 指定
FUTURE_TIMESTAMP_TOLERANCE_S = 5
MAX_READBACK_BYTES = 2_097_152


def _reject_non_finite_json_constant(value: str) -> None:
    raise ValueError(f"non-standard JSON constant: {value}")


def _parse_finite_json_float(value: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError("JSON number exceeds finite float range")
    return parsed


def _error_envelope(*, reason: str, sha256: str | None = None) -> dict[str, Any]:
    """Return a contract-valid read failure without exposing receipt content."""
    return make_envelope(
        state="ERROR",
        source=f"genesis://{READBACK_REL}",
        data={"reason": reason},
        freshness="UNKNOWN",
        sha256=sha256,
        evidence_refs=[f"genesis://{READBACK_REL}"],
        note="FCRP readback source could not be parsed as a valid object",
    )


def collect_fcrp_view(genesis_root: Path) -> dict[str, Any]:
    """构造 FCRP 只读视图（envelope 包装），零生产读取。"""
    readback_path = genesis_root / READBACK_REL
    impl_path = genesis_root / FCRP_IMPL_REL

    raw, readback_meta = read_file_provenance(
        readback_path,
        display_source=f"genesis://{READBACK_REL}",
        max_bytes=MAX_READBACK_BYTES,
    )
    if raw is None:
        if readback_meta.get("state") == "MISSING":
            return make_envelope(
                state="MISSING",
                source=f"genesis://{READBACK_REL}",
                data={"reason": "FCRP 回执源不存在"},
                freshness="UNKNOWN",
                note="FCRP readback source absent",
            )
        return make_envelope(
            state="ERROR",
            source=f"genesis://{READBACK_REL}",
            data={"reason": f"FCRP 回执读取失败：{readback_meta.get('note', 'UNKNOWN')}"},
            freshness="UNKNOWN",
            sha256=readback_meta.get("sha256"),
            evidence_refs=[f"genesis://{READBACK_REL}"],
            note="FCRP readback source rejected by bounded read-only boundary",
        )

    readback_sha = hashlib.sha256(raw).hexdigest()
    try:
        readback = json.loads(
            raw.decode("utf-8"),
            parse_constant=_reject_non_finite_json_constant,
            parse_float=_parse_finite_json_float,
        )
    except (UnicodeDecodeError, ValueError):
        return _error_envelope(reason="FCRP 回执不是有效 UTF-8 JSON", sha256=readback_sha)
    if not isinstance(readback, dict):
        return _error_envelope(reason="FCRP 回执根对象不是 JSON object", sha256=readback_sha)

    assessment = readback.get("assessment", {})
    if not isinstance(assessment, dict):
        return _error_envelope(reason="FCRP 回执 assessment 不是 JSON object", sha256=readback_sha)
    implementation = assessment.get(
        "federated_config_readonly_projection_implementation", "UNKNOWN"
    )
    fleet = readback.get("fleet_ops", {})
    if not isinstance(fleet, dict):
        return _error_envelope(reason="FCRP 回执 fleet_ops 不是 JSON object", sha256=readback_sha)
    observed_at = readback.get("observed_at")
    # 只按源时间判新鲜度，不用采集时刻洗白（与候选修复一致）
    from datetime import datetime, timezone
    source_state = "UNKNOWN"
    age: int | None = None
    try:
        obs = datetime.fromisoformat(str(observed_at).replace("Z", "+00:00"))
        elapsed_seconds = (datetime.now(timezone.utc) - obs).total_seconds()
        if elapsed_seconds >= -FUTURE_TIMESTAMP_TOLERANCE_S:
            age = max(0, int(elapsed_seconds))
            source_state = "STALE" if age > FRESHNESS_TTL_S else "HEALTHY"
    except (ValueError, TypeError):
        pass

    if implementation == "NOT_FOUND_IN_OBSERVED_TRACKED_CHECKOUT":
        source_state = "DEGRADED" if source_state == "HEALTHY" else source_state

    # FCRP's configuration-domain states are more specific than the
    # Observatory envelope vocabulary.  Convert them at this boundary so a
    # fresh source never raises from make_envelope with an unsupported state.
    state = {
        "HEALTHY": "NORMAL",
        "DEGRADED": "ANOMALY",
    }.get(source_state, source_state)

    projection = {
        "config_id": "federated-config-readonly-projection",
        "authority_ref": f"evidence://{readback_path.stem}",
        "owner": "Track-I / Fleet Ops Owner（待本人签收）",
        "target_ref": f"unit-mac-03:{fleet.get('path', 'UNKNOWN')}@{fleet.get('head', 'UNKNOWN')}",
        "desired_revision": "11-fields-contract@20261206",
        "observed_revision": implementation,
        "drift_state": "DRIFT" if implementation != "11-fields-contract@20261206" else "NONE",
        "last_verified_at": observed_at,
        "change_receipt": readback.get("evidence_id", "UNKNOWN"),
        "rollback_ref": "N/A（只读投影，无生产写入）",
        "recovery_status": assessment.get("recovery_status", "UNKNOWN"),
        "adoption_level": "L0（候选，未采纳）",
    }

    _, impl_meta = read_file_provenance(
        impl_path,
        display_source=f"genesis://{FCRP_IMPL_REL}",
        max_bytes=MAX_READBACK_BYTES,
    )
    impl_sha = impl_meta.get("sha256")
    return make_envelope(
        state=state,
        source=f"genesis://{READBACK_REL}",
        data=projection,
        observed_at=observed_at,
        source_time_utc=observed_at,
        freshness=(
            "STALE"
            if source_state == "STALE"
            else "FRESH"
            if source_state in ("HEALTHY", "DEGRADED")
            else "UNKNOWN"
        ),
        age_seconds=age,
        freshness_threshold_s=FRESHNESS_TTL_S,
        sha256=readback_sha,
        evidence_refs=[f"genesis://{READBACK_REL}#assessment"],
        note=(
            f"FCRP 只读候选；候选层实现器 SHA-256={impl_sha or 'MISSING'}（非集成制品哈希）；"
            "候选经 kimi 独立复核 PASS（14/14），未采纳、未接生产"
        ),
    )
