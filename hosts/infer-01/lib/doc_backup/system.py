"""系统健康/数据源/组件汇总（只读）。"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from . import archives, jobs, models
from .common import ApiError, DataUnavailable, human_size, iso, mtime_iso, now_iso, parse_iso, utc_now

AUDIT_FILE_NAME = "audit.jsonl"
CAPACITY_FILE_NAME = "capacity.json"
DEFAULT_NAS_ROOTS = ("archive", "doc-backup", "monitoring", "office")


def append_audit(state_dir: Path, job: str, result: str, request_id: str) -> None:
    """仅记录元数据，严禁写入 token 或请求头。"""
    state_dir.mkdir(parents=True, exist_ok=True)
    row = {"time": now_iso(), "job": job or "all", "result": result,
           "request_id": request_id or "-"}
    with (Path(state_dir) / AUDIT_FILE_NAME).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def read_audit(state_dir: Path, limit: int = 20) -> dict:
    path = Path(state_dir) / AUDIT_FILE_NAME
    if not path.is_file():
        return {"ok": True, "available": False, "total": 0, "limit": limit, "items": []}
    rows = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                rows.append(obj)
    except OSError:
        return {"ok": True, "available": False, "total": 0, "limit": limit, "items": []}
    return {"ok": True, "available": True, "total": len(rows), "limit": limit,
            "items": list(reversed(rows[-limit:]))}


def _capacity_cfg(cfg: dict) -> tuple[str, str, list[str]]:
    cap = (cfg or {}).get("capacity") if isinstance(cfg, dict) else None
    cap = cap if isinstance(cap, dict) else {}
    server = (cfg or {}).get("server", {}) if isinstance(cfg, dict) else {}
    base = str(cap.get("nas_backup_root") or server.get("nas_backup_root") or "/home/xiamingxing/backups").rstrip("/")
    host = str(cap.get("nas_host") or server.get("archive_index_host") or "unit-nas-01")
    roots = cap.get("roots") or list(DEFAULT_NAS_ROOTS)
    if isinstance(roots, str):
        roots = [r.strip() for r in roots.split(",") if r.strip()]
    return host, base, [str(r) for r in roots]


def read_capacity(cfg: dict, state_dir: Path) -> dict:
    """只读本地缓存；请求路径绝不触发 SSH/重扫描。"""
    host, base, roots = _capacity_cfg(cfg)
    path = Path(state_dir) / CAPACITY_FILE_NAME
    cached = None
    if path.is_file():
        try:
            obj = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(obj, dict):
                cached = obj
        except (OSError, ValueError):
            cached = None
    if cached is None:
        return {
            "available": False,
            "source": host,
            "generated_at": None,
            "roots": [{"name": r, "path": f"{base}/{r}", "status": "unknown",
                       "size_bytes": None, "size_display": "unknown"} for r in roots],
        }
    by_name = {str(x.get("name")): x for x in (cached.get("roots") or []) if isinstance(x, dict)}
    out = []
    for r in roots:
        row = by_name.get(r)
        if row is None:
            out.append({"name": r, "path": f"{base}/{r}", "status": "unknown",
                        "size_bytes": None, "size_display": "unknown"})
        else:
            out.append(row)
    return {"available": True, "source": cached.get("source") or host,
            "generated_at": cached.get("generated_at"), "roots": out,
            "error": cached.get("error")}


def refresh_capacity(cfg: dict, state_dir: Path) -> dict:
    """CLI 触发：SSH 到 NAS 执行 du -sk，原子写入缓存。"""
    host, base, roots = _capacity_cfg(cfg)
    paths = [f"{base}/{r}" for r in roots]
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", host,
           "du -sk " + " ".join(paths)]
    sizes: dict[str, int] = {}
    error = None
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        for line in proc.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) != 2:
                sp = line.split(None, 1)
                if len(sp) != 2:
                    continue
                parts = sp
            try:
                kb = int(parts[0])
            except ValueError:
                continue
            pth = parts[1].strip().rstrip("/")
            sizes[pth] = kb * 1024
        if proc.returncode != 0:
            error = (proc.stderr or f"ssh exit {proc.returncode}").strip()[:300]
    except (OSError, subprocess.SubprocessError) as exc:
        error = f"{exc.__class__.__name__}: {exc}"
    rows = []
    for r, pth in zip(roots, paths):
        if pth in sizes:
            rows.append({"name": r, "path": pth, "status": "ok", "size_bytes": sizes[pth],
                         "size_display": human_size(sizes[pth])})
        else:
            rows.append({"name": r, "path": pth, "status": "unknown",
                         "size_bytes": None, "size_display": "unknown"})
    payload = {"source": host, "generated_at": now_iso(), "roots": rows, "error": error}
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / CAPACITY_FILE_NAME
    tmp = path.with_name(f".{path.name}.{__import__('os').getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return payload


def _display_path(path: Path) -> str:
    text = str(path)
    home = str(Path.home())
    return "~" + text[len(home):] if text.startswith(home) else text


def _token_configured(cfg: dict) -> bool:
    server = cfg.get("server", {}) if isinstance(cfg, dict) else {}
    token_file = server.get("token_file")
    if not token_file:
        return False
    path = Path(str(token_file)).expanduser()
    try:
        return bool(path.read_text(encoding="utf-8").strip())
    except OSError:
        return False


def _job_freshness(cfg: dict, state: dict, now) -> tuple[bool, list[str]]:
    max_age_h = float((cfg.get("server") or {}).get("max_age_hours", 26))
    failing = []
    jobs_state = state.get("jobs") or {}
    for job in cfg.get("jobs", []):
        name = job.get("name")
        st = jobs_state.get(name)
        if not isinstance(st, dict) or not st:
            failing.append(name)
            continue
        if st.get("status") != "ok":
            failing.append(name)
            continue
        dt = parse_iso(st.get("last_run"))
        if dt is None or (now - dt).total_seconds() / 3600.0 > max_age_h:
            failing.append(name)
    return (not failing), failing


def build_system(cfg: dict, state_dir: Path) -> dict:
    now = utc_now()
    state_path = Path(state_dir) / "state.json"
    state = jobs.load_state(state_dir)
    jobs_ok, failing_jobs = _job_freshness(cfg, state, now)

    archives_data = None
    archives_error = None
    try:
        archives_data = archives.load_archive_index(cfg, state_dir)
    except ApiError as exc:
        archives_error = exc
    models_data = None
    models_error = None
    try:
        models_data = models.load_models(cfg)
    except ApiError as exc:
        models_error = exc

    server = (cfg.get("server") or {}) if isinstance(cfg, dict) else {}
    bind = f"{server.get('bind', '100.68.80.44')}:{server.get('port', 18500)}"
    service = {
        "name": "doc-backup",
        "bind": bind,
        "vip": server.get("vip", "svc:doc-backup"),
        "url": server.get("public_url", "http://doc-backup.starling-lungfish.ts.net/"),
        "status": "ok",
        "version": server.get("version"),
    }

    run_status = "ok" if (state and jobs_ok) else ("degraded" if state else "unknown")
    agents = [
        {"name": "com.fleetops.doc-backup-server", "scope": "infer-01",
         "status": "ok", "source": "self"},
        {"name": "com.fleetops.doc-backup-run", "scope": "infer-01",
         "status": run_status, "source": "state.json"},
        {"name": "com.fleetops.doc-backup-tunnel", "scope": "unit-mac-04",
         "status": "unknown", "source": "remote-unavailable"},
    ]

    state_readable = state_path.is_file()
    if archives_data:
        a_fresh = archives_data["index"]["freshness"]
        a_status = {"current": "ok", "stale": "degraded", "unknown": "unknown"}.get(a_fresh, "unknown")
        a_updated = archives_data["index"].get("updated_at")
        a_source = archives_data["index"].get("source") or archives.DEFAULT_SOURCE
    else:
        a_status = "unknown"
        a_updated = None
        a_source = archives.DEFAULT_SOURCE

    ssot = models.ssot_path(cfg)
    if models_data:
        m_status = "ok"
        m_updated = models_data.get("inventory_generated_at") or mtime_iso(ssot)
    else:
        m_status = "unknown"
        m_updated = mtime_iso(ssot)

    data_sources = [
        {"name": "state.json", "path": _display_path(state_path),
         "status": "ok" if state_readable else "unknown",
         "updated_at": mtime_iso(state_path)},
        {"name": "archive-index", "path": a_source, "status": a_status, "updated_at": a_updated},
        {"name": "model-ssot", "path": "tools/model_fleet/ssot/models-inventory.yaml",
         "status": m_status, "updated_at": m_updated},
    ]

    checked_at = now_iso()
    backup_status = "ok" if jobs_ok and state else ("degraded" if state else "fail")
    backup_msg = "所有作业处于健康窗口内" if jobs_ok and state else (
        "需要关注：" + "、".join(str(x) for x in failing_jobs) if failing_jobs else "尚无运行状态")
    archive_status: str
    if archives_data:
        index = archives_data["index"]
        archive_status = {"current": "ok", "stale": "degraded", "unknown": "unknown"}.get(index["freshness"], "unknown")
        age_h = index.get("freshness_age_hours")
        max_h = index.get("freshness_max_age_hours")
        archive_msg = (f"{index['entry_count']} 个文件 · 约 {index['total_bytes'] / (1024 ** 3):.1f} GiB · "
                       f"{archives.freshness_label(index['freshness'])}"
                       + (f"（age={age_h}h / max={max_h}h）" if age_h is not None else "（age unknown）"))
    else:
        archive_status = "unknown"
        archive_msg = f"归档索引不可用：{archives_error.message if archives_error else '未知原因'}"
    if models_data:
        model_status = "ok"
        summary = models_data["summary"]
        model_msg = f"{summary['model_count']} 个模型 · 约 {summary['total_size_display']} · 四层库存"
        health_status = "ok"
        health_msg = f"健康快照 {summary.get('health_generated_at') or 'unknown'}"
        health_checked = summary.get("health_generated_at")
    else:
        model_status = "unknown"
        model_msg = f"模型清单不可用：{models_error.message if models_error else '未知原因'}"
        health_status = "unknown"
        health_msg = "模型 SSOT 不可用，无法确认健康快照"
        health_checked = None
    if models_data:
        h = models_data.get("health") or {}
        if h.get("generated_at"):
            nodes = h.get("nodes") or []
            ok_count = sum(1 for n in nodes if n.get("status") == "ok")
            fresh = models_data["summary"].get("health_freshness", "unknown")
            age_h = models_data["summary"].get("health_age_hours")
            max_h = models_data["summary"].get("health_max_age_hours")
            if fresh == "stale":
                health_status = "degraded"
            elif fresh == "unknown":
                health_status = "unknown"
                health_msg = "健康快照时间无法解析"
            elif ok_count == len(nodes) and nodes:
                health_status = "ok"
            else:
                health_status = "degraded"
            if fresh != "unknown":
                health_msg = (f"健康节点 {ok_count}/{len(nodes)} · 快照 {h['generated_at']} · "
                              f"age={age_h}h / max={max_h}h（{fresh}）")
            health_checked = h["generated_at"]
        else:
            health_status = "unknown"
            health_msg = "尚无健康快照"

    nas_capacity = read_capacity(cfg, state_dir)
    cap_ok = nas_capacity.get("available") and all(
        r.get("status") == "ok" for r in nas_capacity.get("roots", []))
    cap_status = "ok" if cap_ok else "unknown"
    if nas_capacity.get("available"):
        cap_msg = " · ".join(
            f"{r['name']}={r.get('size_display', 'unknown')}" for r in nas_capacity.get("roots", []))
        if not cap_ok:
            cap_msg += "（部分根目录 unknown）"
    else:
        cap_msg = "容量缓存尚未生成（unknown）"
    audit_recent = read_audit(state_dir, 20)

    verify_file, verify_max_age = archives.verify_path(cfg, state_dir)
    verify_data = archives.load_archive_verify(cfg, state_dir)
    if not verify_data.get("available"):
        v_status = "unknown"
        v_checked = "unknown"
        v_msg = verify_data.get("message") or verify_data.get("error") or "尚无归档一致性校验记录"
        # 若文件存在但 JSON 损坏，保留错误信息；无记录保持 unknown（绝不视为 ok）。
    elif verify_data.get("status") == "running":
        v_status = "unknown"
        v_checked = verify_data.get("started_at") or "unknown"
        v_msg = f"校验进行中 · 已处理 {verify_data.get('total', 0)} 项"
    else:
        v_checked = verify_data.get("finished_at") or verify_data.get("started_at") or "unknown"
        finished_dt = parse_iso(v_checked)
        v_age = round(max(0.0, (now - finished_dt).total_seconds() / 3600.0), 2) if finished_dt else None
        if verify_data.get("failed", 0) or verify_data.get("missing", 0):
            v_status = "fail"
        elif verify_data.get("status") == "error":
            v_status = "degraded"
        elif verify_data.get("status") == "completed" and verify_data.get("ok_boolean") is True:
            v_status = "ok"
        else:
            v_status = "unknown"
        v_msg = (f"total={verify_data.get('total', 0)} ok={verify_data.get('ok_count', 0)} "
                 f"failed={verify_data.get('failed', 0)} missing={verify_data.get('missing', 0)}")
        if v_age is None:
            if v_status == "ok":
                v_status = "unknown"
            v_msg += "（时间不可解析 unknown）"
        elif v_age > verify_max_age and v_status == "ok":
            v_status = "unknown"
            v_msg += f" · 已超过 max_age={verify_max_age}h（unknown）"
        else:
            v_msg += f" · age={v_age}h / max={verify_max_age}h"
        if verify_data.get("error"):
            v_msg += f" · {verify_data.get('error')}"
    verify_out = {**verify_data, "max_age_hours": verify_max_age}
    verify_status_for_source = "ok" if verify_data.get("available") else "unknown"
    data_sources.append({
        "name": "archive-verify", "path": _display_path(verify_file),
        "status": verify_status_for_source,
        "updated_at": mtime_iso(verify_file),
    })

    checks = [
        {"id": "service-health", "name": "服务存活", "status": "ok",
         "message": "服务响应正常", "checked_at": checked_at, "source": "self"},
        {"id": "backup-freshness", "name": "备份新鲜度", "status": backup_status,
         "message": backup_msg, "checked_at": checked_at, "source": "state.json"},
        {"id": "archive-index", "name": "归档索引", "status": archive_status,
         "message": archive_msg, "checked_at": checked_at, "source": "archive-index.jsonl"},
        {"id": "archive-integrity", "name": "归档一致性", "status": v_status,
         "message": v_msg, "checked_at": v_checked, "source": "archive-verify.json"},
        {"id": "model-inventory", "name": "模型清单", "status": model_status,
         "message": model_msg, "checked_at": checked_at, "source": "models-inventory.yaml"},
        {"id": "model-health", "name": "模型节点健康", "status": health_status,
         "message": health_msg, "checked_at": health_checked or checked_at,
         "source": ((models_data or {}).get("health") or {}).get("source") or "health-*.json"},
        {"id": "nas-capacity", "name": "NAS 容量", "status": cap_status,
         "message": cap_msg, "checked_at": nas_capacity.get("generated_at") or "unknown",
         "source": f"{CAPACITY_FILE_NAME}（缓存）"},
    ]

    overall = "ok"
    for c in checks:
        if c["status"] == "fail":
            overall = "fail"
            break
        if c["status"] in ("degraded", "unknown"):
            overall = "degraded" if overall == "ok" else overall

    return {
        "ok": True,
        "generated_at": checked_at,
        "status": overall,
        "service": service,
        "agents": agents,
        "data_sources": data_sources,
        "checks": checks,
        "capacity": {
            "nas": nas_capacity,
            "models": [
                {"id": t["id"], "label": t["label"], "node": t["node"],
                 "status": t.get("status", "unknown"), "model_count": t.get("model_count"),
                 "size_bytes": t.get("size_bytes"), "size_display": t.get("size_display", "unknown")}
                for t in (models_data or {}).get("tiers", [])
            ] if models_data else [],
        },
        "audit": audit_recent,
        "archive_verify": verify_out,
        "security": {
            "token_configured": _token_configured(cfg),
            "public_exposure": "unknown",
            "assets_self_contained": True,
        },
    }
