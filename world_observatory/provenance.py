"""Epistemic status semantics and source provenance helpers (V0.2).

Strictly separates NORMAL, ANOMALY, STALE, EMPTY, MISSING, ERROR, and UNKNOWN.
Never fabricates live state, never coerces UNKNOWN into NORMAL/STALE,
and never labels a historical file 'verified' unless an expected SHA-256 is pinned and matched.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

STATES = frozenset(("NORMAL", "ANOMALY", "STALE", "EMPTY", "MISSING", "ERROR", "UNKNOWN"))

# macOS/iCloud 云同步占位符标志: 文件内容未落地本地, 读取会阻塞。
SF_DATALESS = 0x40000000

STATE_LABELS_ZH = {
    "NORMAL": "正常",
    "ANOMALY": "异常",
    "STALE": "陈旧",
    "EMPTY": "空值",
    "MISSING": "缺测",
    "ERROR": "错误",
    "UNKNOWN": "未知",
}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_utc(dt: datetime | None = None) -> str:
    return (dt or utc_now()).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_timestamp(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def age_seconds_from_dt(dt: datetime | None, now: datetime | None = None) -> int | None:
    if dt is None:
        return None
    ref = now or utc_now()
    delta = int((ref - dt).total_seconds())
    # Reject future timestamps (> 5s clock skew tolerance) as UNKNOWN instead of clamping to 0
    if delta < -5:
        return None
    return max(0, delta)


def classify_freshness(
    age_seconds: int | None,
    threshold_seconds: int | None,
    *,
    sealed_historical: bool = False,
    digest_pinned: bool = False,
) -> str:
    """Classify temporal freshness without coercing UNKNOWN or negative ages into FRESH/STALE."""
    if sealed_historical:
        return "SEALED_HISTORICAL" if digest_pinned else "HISTORICAL_UNPINNED"
    if age_seconds is None or threshold_seconds is None or age_seconds < 0:
        return "UNKNOWN"
    return "STALE" if age_seconds > threshold_seconds else "FRESH"


def make_envelope(
    *,
    state: str,
    source: str,
    data: Any,
    observed_at: str | None = None,
    source_time_utc: str | None = None,
    freshness: str = "UNKNOWN",
    age_seconds: int | None = None,
    freshness_threshold_s: int | None = None,
    sha256: str | None = None,
    digest_pinned: bool = False,
    evidence_refs: list[str] | None = None,
    note: str = "",
) -> dict[str, Any]:
    if state not in STATES:
        raise ValueError(f"Invalid observatory state: {state!r}")
    return {
        "state": state,
        "state_label": STATE_LABELS_ZH[state],
        "source": source,
        "observed_at": observed_at or iso_utc(),
        "source_time_utc": source_time_utc,
        "freshness": freshness,
        "age_seconds": age_seconds,
        "freshness_threshold_s": freshness_threshold_s,
        "sha256": sha256,
        "digest_pinned": digest_pinned,
        "evidence_refs": list(evidence_refs or []),
        "note": note,
        "data": data,
    }


def read_file_provenance(
    path: Path,
    *,
    display_source: str | None = None,
    max_bytes: int = 2_097_152,
    freshness_threshold_s: int | None = None,
    sealed_historical: bool = False,
    expected_sha256: str | None = None,
) -> tuple[bytes | None, dict[str, Any]]:
    """Safely read a regular file (no symlinks) and return (raw_bytes, meta)."""
    label = display_source or str(path)
    now = utc_now()
    obs = iso_utc(now)
    pinned = bool(expected_sha256)
    try:
        if path.is_symlink():
            return None, {
                "state": "ERROR",
                "source": label,
                "observed_at": obs,
                "source_time_utc": None,
                "freshness": "UNKNOWN",
                "age_seconds": None,
                "freshness_threshold_s": freshness_threshold_s,
                "sha256": None,
                "digest_pinned": pinned,
                "note": "Symlink rejected by read-only boundary",
            }
        if not path.exists():
            return None, {
                "state": "MISSING",
                "source": label,
                "observed_at": obs,
                "source_time_utc": None,
                "freshness": "MISSING",
                "age_seconds": None,
                "freshness_threshold_s": freshness_threshold_s,
                "sha256": None,
                "digest_pinned": pinned,
                "note": "Source file not found",
            }
        if not path.is_file():
            return None, {
                "state": "ERROR",
                "source": label,
                "observed_at": obs,
                "source_time_utc": None,
                "freshness": "UNKNOWN",
                "age_seconds": None,
                "freshness_threshold_s": freshness_threshold_s,
                "sha256": None,
                "digest_pinned": pinned,
                "note": "Source path is not a regular file",
            }
        st = path.stat()
        if st.st_size > max_bytes:
            return None, {
                "state": "ERROR",
                "source": label,
                "observed_at": obs,
                "source_time_utc": iso_utc(datetime.fromtimestamp(st.st_mtime, timezone.utc)),
                "freshness": "UNKNOWN",
                "age_seconds": None,
                "freshness_threshold_s": freshness_threshold_s,
                "sha256": None,
                "digest_pinned": pinned,
                "note": f"File exceeds size cap ({st.st_size} > {max_bytes})",
            }
        # 云同步占位文件(dataless)内容未落地本地, 读取会阻塞 ⇒ 标记为不可读而非挂起。
        if getattr(st, "st_flags", 0) & SF_DATALESS:
            return None, {
                "state": "ERROR",
                "source": label,
                "observed_at": obs,
                "source_time_utc": iso_utc(datetime.fromtimestamp(st.st_mtime, timezone.utc)),
                "freshness": "UNKNOWN",
                "age_seconds": None,
                "freshness_threshold_s": freshness_threshold_s,
                "sha256": None,
                "digest_pinned": pinned,
                "note": "File is a cloud-sync placeholder (dataless); content not materialized locally",
            }
        raw = path.read_bytes()
    except OSError as exc:
        return None, {
            "state": "ERROR",
            "source": label,
            "observed_at": obs,
            "source_time_utc": None,
            "freshness": "UNKNOWN",
            "age_seconds": None,
            "freshness_threshold_s": freshness_threshold_s,
            "sha256": None,
            "digest_pinned": pinned,
            "note": f"Read error: {exc.__class__.__name__}",
        }

    digest = hashlib.sha256(raw).hexdigest()
    mtime_dt = datetime.fromtimestamp(st.st_mtime, timezone.utc)
    age_s = age_seconds_from_dt(mtime_dt, now)

    if expected_sha256 and digest != expected_sha256:
        return None, {
            "state": "ERROR",
            "source": label,
            "observed_at": obs,
            "source_time_utc": iso_utc(mtime_dt),
            "freshness": "UNKNOWN",
            "age_seconds": age_s,
            "freshness_threshold_s": freshness_threshold_s,
            "sha256": digest,
            "digest_pinned": True,
            "note": f"SHA-256 mismatch (expected {expected_sha256[:12]}..., got {digest[:12]}...)",
        }

    fresh = classify_freshness(
        age_s,
        freshness_threshold_s,
        sealed_historical=sealed_historical,
        digest_pinned=pinned,
    )
    if fresh == "STALE":
        state = "STALE"
    elif fresh == "UNKNOWN":
        state = "UNKNOWN"
    else:
        state = "NORMAL"

    if sealed_historical and pinned:
        note = "Sealed historical evidence verified (pinned SHA-256 matched)"
    elif sealed_historical:
        note = "Historical file read (unpinned digest; no expected SHA-256 supplied)"
    else:
        note = "File read succeeded"

    return raw, {
        "state": state,
        "source": label,
        "observed_at": obs,
        "source_time_utc": iso_utc(mtime_dt),
        "freshness": fresh,
        "age_seconds": age_s,
        "freshness_threshold_s": freshness_threshold_s,
        "sha256": digest,
        "digest_pinned": pinned,
        "note": note,
    }


def read_json_envelope(
    path: Path,
    *,
    display_source: str | None = None,
    freshness_threshold_s: int | None = None,
    sealed_historical: bool = False,
    expected_sha256: str | None = None,
    evidence_refs: list[str] | None = None,
) -> dict[str, Any]:
    raw, meta = read_file_provenance(
        path,
        display_source=display_source,
        freshness_threshold_s=freshness_threshold_s,
        sealed_historical=sealed_historical,
        expected_sha256=expected_sha256,
    )
    refs = list(evidence_refs or [meta["source"]])
    if raw is None:
        return make_envelope(
            state=meta["state"],
            source=meta["source"],
            data=None,
            observed_at=meta["observed_at"],
            source_time_utc=meta["source_time_utc"],
            freshness=meta["freshness"],
            age_seconds=meta["age_seconds"],
            freshness_threshold_s=freshness_threshold_s,
            sha256=meta["sha256"],
            digest_pinned=meta["digest_pinned"],
            evidence_refs=refs,
            note=meta["note"],
        )
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return make_envelope(
            state="ERROR",
            source=meta["source"],
            data=None,
            observed_at=meta["observed_at"],
            source_time_utc=meta["source_time_utc"],
            freshness=meta["freshness"],
            age_seconds=meta["age_seconds"],
            freshness_threshold_s=freshness_threshold_s,
            sha256=meta["sha256"],
            digest_pinned=meta["digest_pinned"],
            evidence_refs=refs,
            note=f"JSON parse error: {exc}",
        )
    state = meta["state"]
    if parsed == {} or parsed == []:
        state = "EMPTY"
    return make_envelope(
        state=state,
        source=meta["source"],
        data=parsed,
        observed_at=meta["observed_at"],
        source_time_utc=meta["source_time_utc"],
        freshness=meta["freshness"],
        age_seconds=meta["age_seconds"],
        freshness_threshold_s=freshness_threshold_s,
        sha256=meta["sha256"],
        digest_pinned=meta["digest_pinned"],
        evidence_refs=refs,
        note=meta["note"],
    )
