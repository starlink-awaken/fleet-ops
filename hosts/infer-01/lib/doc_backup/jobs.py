"""备份任务（jobs）只读视图：把 state.json + 配置归一化为 API/页面可消费结构。"""
from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

from .common import JobNotFound, iso, now_iso, parse_iso, parse_paging

STATUS_MAP = {
    "ok": "success",
    "success": "success",
    "error": "failed",
    "failed": "failed",
    "fail": "failed",
    "running": "running",
}


def load_state(state_dir: Path) -> dict:
    path = Path(state_dir) / "state.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _snapshot_root_pattern(job: dict) -> str:
    dest = str(job.get("dest") or "")
    path = dest.split(":", 1)[1] if ":" in dest and not dest.startswith("/") else dest
    path = path.rstrip("/")
    return f"{path}/snapshots/<ts>/" if path else ""


def _last_run(job_cfg: dict, state: dict) -> dict | None:
    st = (state.get("jobs") or {}).get(job_cfg.get("name"))
    if not isinstance(st, dict) or not st:
        return None
    raw_status = str(st.get("status") or "unknown")
    status = STATUS_MAP.get(raw_status, "unknown")
    duration = st.get("duration_s")
    duration_ok = isinstance(duration, (int, float)) and duration >= 0
    started_at = st.get("started_at")
    finished_at = st.get("finished_at") if status != "running" else None
    started_at_derived = False

    if status == "running":
        # 旧版 running 状态把开始时刻存放在 last_run；新版 started_at 优先。
        if not started_at:
            started_at = st.get("last_run")
        finished_at = None
    else:
        if not finished_at:
            finished_at = st.get("last_run")
        if not started_at:
            finished_dt = parse_iso(finished_at)
            if finished_dt is not None and duration_ok:
                started_at = iso(finished_dt - timedelta(seconds=float(duration)))
                started_at_derived = True
        elif not finished_at:
            started_dt = parse_iso(started_at)
            if started_dt is not None and duration_ok:
                finished_at = iso(started_dt + timedelta(seconds=float(duration)))

    out = {
        "status": status,
        "started_at": started_at if started_at else None,
        "finished_at": finished_at,
        "snapshot": st.get("snapshot"),
        "error": st.get("error"),
    }
    if started_at_derived:
        out["started_at_derived"] = True
    return out


def _job_row(job_cfg: dict, state: dict) -> dict:
    return {
        "name": job_cfg.get("name"),
        "source_paths": list(job_cfg.get("sources") or []),
        "dest": _snapshot_root_pattern(job_cfg),
        "schedule": job_cfg.get("schedule") or "04:35",
        "keep": int(job_cfg.get("keep") or 7),
        "last_run": _last_run(job_cfg, state),
        "snapshots": None,
    }


def api_jobs(cfg: dict, state_dir: Path, params: dict | None = None) -> dict:
    params = params or {}
    state = load_state(state_dir)
    job_filter = (params.get("job") or [None])[0]
    rows = []
    for job_cfg in cfg.get("jobs", []):
        if job_filter and job_cfg.get("name") != job_filter:
            continue
        rows.append(_job_row(job_cfg, state))
    if job_filter and not rows:
        raise JobNotFound(f"未知的备份任务：{job_filter}")
    return {
        "ok": True,
        "generated_at": now_iso(),
        "jobs": rows,
    }


def _history_rows(job_cfg: dict, state: dict) -> list[dict] | None:
    st = (state.get("jobs") or {}).get(job_cfg.get("name")) or {}
    raw = st.get("snapshots")
    if not isinstance(raw, list):
        return None
    rows = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        rows.append({
            "ts": entry.get("ts") or entry.get("timestamp"),
            "path": entry.get("path"),
            "status": entry.get("status") or "unknown",
            "retention": entry.get("retention") or "unknown",
            "source": entry.get("source") or "state.json",
            "error": entry.get("error"),
        })
    rows.sort(key=lambda r: str(r.get("ts") or ""), reverse=True)
    return rows


def api_snapshots(cfg: dict, state_dir: Path, job_name: str, params: dict | None) -> dict:
    params = params or {}
    job_cfg = next((j for j in cfg.get("jobs", []) if j.get("name") == job_name), None)
    if job_cfg is None:
        raise JobNotFound(f"未知的备份任务：{job_name}")
    limit, offset, page = parse_paging(params)
    state = load_state(state_dir)
    rows = _history_rows(job_cfg, state)
    if rows is None:
        return {
            "ok": True,
            "job": job_name,
            "generated_at": now_iso(),
            "history_available": False,
            "total": 0,
            "limit": limit,
            "offset": offset,
            "page": page,
            "snapshots": [],
        }
    return {
        "ok": True,
        "job": job_name,
        "generated_at": now_iso(),
        "history_available": True,
        "total": len(rows),
        "limit": limit,
        "offset": offset,
        "page": page,
        "snapshots": rows[offset:offset + limit],
    }
