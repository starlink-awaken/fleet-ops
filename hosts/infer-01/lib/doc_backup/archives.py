"""NAS 归档索引的只读适配：本地镜像 + 查询/排序/分页 + 刷新。"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

from .common import (
    DataUnavailable,
    InvalidQuery,
    iso,
    mtime_iso,
    now_iso,
    parse_iso,
    parse_limit,
    parse_offset,
    parse_paging,
    parse_q,
    parse_sort,
    utc_now,
)

JSONL_NAME = "archive-index.jsonl"
MD_NAME = "archive-index.md"
META_NAME = "archive-index-meta.json"
VERIFY_NAME = "archive-verify.json"
DEFAULT_SOURCE = "/home/xiamingxing/backups/archive/index.jsonl"
VERIFY_DEFAULT_MAX_AGE_HOURS = 168.0  # 7 天

CATEGORY_LABELS = {
    "codex_session": "会话归档",
    "agent_session": "Agent 会话",
    "model_archive": "模型归档",
    "workspace_archive": "工作区归档",
    "other": "其他",
}

SORT_FIELDS = ("name", "size_bytes", "mtime")


def archive_dir(cfg: dict | None, state_dir: Path) -> Path:
    server = (cfg or {}).get("server", {}) if isinstance(cfg, dict) else {}
    raw = server.get("archive_index_dir")
    return Path(raw).expanduser() if raw else Path(state_dir)


def archive_paths(cfg: dict | None, state_dir: Path) -> dict[str, Path]:
    root = archive_dir(cfg, state_dir)
    return {
        "jsonl": root / JSONL_NAME,
        "md": root / MD_NAME,
        "meta": root / META_NAME,
    }


def classify_category(rel_path: str) -> str:
    parts = rel_path.replace("\\", "/").lstrip("./").split("/")
    top = parts[0] if parts else ""
    if top in ("sessions-bulk-20261217", "2026-11-22-01a2031a"):
        return "codex_session"
    if top == "agent-sessions-20261217":
        return "agent_session"
    if top == "model-fleet-20261217":
        sub = parts[1] if len(parts) > 1 else ""
        return "workspace_archive" if sub == "workspace" else "model_archive"
    return "other"


def _entry_id(rel_path: str) -> str:
    return "arc_" + hashlib.sha256(rel_path.encode("utf-8")).hexdigest()[:16]


def _normalize_sha(value) -> str | None:
    sha = str(value).strip().lower() if value else ""
    if len(sha) == 64 and all(c in "0123456789abcdef" for c in sha):
        return sha
    return None


def load_archive_index(cfg: dict | None, state_dir: Path) -> dict:
    paths = archive_paths(cfg, state_dir)
    index_path = paths["jsonl"]
    try:
        raw = index_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise DataUnavailable(f"归档索引不可读：{index_path}（{exc.__class__.__name__}）") from None

    items = []
    for lineno, line in enumerate(raw.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            raise DataUnavailable(f"归档索引第 {lineno} 行不是合法 JSON") from None
        if not isinstance(obj, dict) or not isinstance(obj.get("path"), str) or not obj["path"]:
            raise DataUnavailable(f"归档索引第 {lineno} 行缺少 path")
        rel = obj["path"].replace("\\", "/").lstrip("./")
        sha = _normalize_sha(obj.get("sha256"))
        try:
            size = int(obj.get("bytes") or 0)
        except (TypeError, ValueError):
            raise DataUnavailable(f"归档索引第 {lineno} 行 bytes 非法") from None
        items.append({
            "id": _entry_id(rel),
            "name": Path(rel).name,
            "category": classify_category(rel),
            "size_bytes": size,
            "mtime": str(obj.get("mtime") or "") or None,
            "path": rel,
            "sha256": sha,
            "hash_status": "recorded" if sha else "unknown",
            "source": "index.jsonl",
        })

    meta = {}
    try:
        meta_obj = json.loads(paths["meta"].read_text(encoding="utf-8"))
        if isinstance(meta_obj, dict):
            meta = meta_obj
    except (OSError, ValueError):
        meta = {}

    updated_at = (
        meta.get("updated_at")
        or meta.get("fetched_at")
        or meta.get("index_updated_at")
        or mtime_iso(index_path)
    )
    max_age = float(((cfg or {}).get("server", {}) if isinstance(cfg, dict) else {})
                    .get("archive_index_max_age_hours", 36.0))
    freshness = "unknown"
    freshness_age_hours = None
    upd_dt = parse_iso(updated_at)
    if upd_dt is not None:
        age_h = max(0.0, (utc_now() - upd_dt).total_seconds() / 3600.0)
        freshness_age_hours = round(age_h, 2)
        freshness = "stale" if age_h > max_age else "current"

    source = meta.get("source") or DEFAULT_SOURCE
    total_bytes = sum(i["size_bytes"] for i in items)
    counts = {}
    for i in items:
        counts[i["category"]] = counts.get(i["category"], 0) + 1
    return {
        "items": items,
        "index": {
            "source": source,
            "updated_at": updated_at,
            "entry_count": len(items),
            "total_bytes": total_bytes,
            "freshness": freshness,
            "freshness_age_hours": freshness_age_hours,
            "freshness_max_age_hours": max_age,
        },
        "meta": meta,
        "category_counts": counts,
        "updated_at": updated_at,
    }


def category_counts(data: dict) -> list[dict]:
    counts = data.get("category_counts") or {}
    return [
        {"id": cid, "label": CATEGORY_LABELS.get(cid, cid), "count": counts.get(cid, 0)}
        for cid in CATEGORY_LABELS if counts.get(cid)
    ]


def _sort_value(item: dict, field: str):
    if field == "name":
        return item["name"].lower()
    if field == "size_bytes":
        return item.get("size_bytes") or 0
    return item.get("mtime") or ""


def api_archives(cfg: dict, state_dir: Path, params: dict | None) -> dict:
    params = params or {}
    data = load_archive_index(cfg, state_dir)
    q = parse_q(params)
    category = ((params.get("category") or [""])[0] or "").strip()
    sort = parse_sort(params, SORT_FIELDS, "-mtime",
                      aliases={"size": "size_bytes", "bytes": "size_bytes", "time": "mtime"})
    limit, offset, page = parse_paging(params)

    items = data["items"]
    if q:
        ql = q.lower()
        items = [
            it for it in items
            if ql in it["name"].lower() or ql in it["path"].lower()
            or ql in it["category"].lower()
        ]
    if category:
        items = [it for it in items if it["category"] == category]

    reverse = sort.startswith("-")
    field = sort[1:] if reverse else sort
    items = sorted(items, key=lambda it: _sort_value(it, field), reverse=reverse)
    total = len(items)
    page_items = items[offset:offset + limit]
    return {
        "ok": True,
        "generated_at": now_iso(),
        "index": data["index"],
        "total": total,
        "limit": limit,
        "offset": offset,
        "page": page,
        "sort": sort,
        "items": page_items,
    }


def read_archive_markdown(cfg: dict, state_dir: Path) -> str:
    path = archive_paths(cfg, state_dir)["md"]
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise DataUnavailable(f"归档索引说明不可读：{path}（{exc.__class__.__name__}）") from None


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _ssh_cat(host: str, remote_path: str) -> str:
    cmd = [
        "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
        host, f"cat {remote_path}",
    ]
    proc = subprocess.run(cmd, capture_output=True, timeout=120)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()[:300]
        raise RuntimeError(f"ssh {host} cat {remote_path} 失败（rc={proc.returncode}）：{err}")
    return proc.stdout.decode("utf-8")


def refresh_archive_index(cfg: dict, state_dir: Path) -> dict:
    """从 NAS 拉取 index.jsonl / INDEX.md 到本地镜像目录（原子写 + meta）。"""
    import shlex

    server = (cfg or {}).get("server", {}) if isinstance(cfg, dict) else {}
    host = server.get("archive_index_host", "unit-nas-01")
    remote_dir = server.get("archive_index_remote_dir", "/home/xiamingxing/backups/archive")
    remote_dir = remote_dir.rstrip("/")
    jsonl_text = _ssh_cat(host, shlex.quote(f"{remote_dir}/index.jsonl"))
    md_text = _ssh_cat(host, shlex.quote(f"{remote_dir}/INDEX.md"))

    rows = [json.loads(line) for line in jsonl_text.splitlines() if line.strip()]
    if not all(isinstance(r, dict) and r.get("path") for r in rows):
        raise RuntimeError("远端 index.jsonl 格式不符（缺少 path）")
    total_bytes = sum(int(r.get("bytes") or 0) for r in rows)

    paths = archive_paths(cfg, state_dir)
    _atomic_write(paths["jsonl"], jsonl_text if jsonl_text.endswith("\n") else jsonl_text + "\n")
    _atomic_write(paths["md"], md_text if md_text.endswith("\n") else md_text + "\n")
    meta = {
        "source": f"{remote_dir}/index.jsonl",
        "remote_host": host,
        "generated_at": now_iso(),
        "updated_at": now_iso(),
        "fetched_at": now_iso(),
        "entry_count": len(rows),
        "total_bytes": total_bytes,
        "index_sha256": hashlib.sha256(jsonl_text.encode("utf-8")).hexdigest(),
        "md_sha256": hashlib.sha256(md_text.encode("utf-8")).hexdigest(),
    }
    _atomic_write(paths["meta"], json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
    return meta


def freshness_label(freshness: str) -> str:
    return {"current": "当前", "stale": "已过期", "unknown": "未知"}.get(freshness, "未知")


def classify_verify_line(line: str) -> tuple[str, str] | None:
    """解析 `sha256sum -c` 的一行输出；忽略空行/警告/噪声。"""
    text = line.strip()
    if not text:
        return None
    if text.startswith("sha256sum: WARNING:") or text.startswith("WARNING:"):
        return None
    suffix_missing = ": FAILED open or read"
    if text.endswith(suffix_missing):
        return "missing", text[: -len(suffix_missing)]
    suffix_failed = ": FAILED"
    if text.endswith(suffix_failed):
        return "failed", text[: -len(suffix_failed)]
    suffix_ok = ": OK"
    if text.endswith(suffix_ok):
        return "ok", text[: -len(suffix_ok)]
    marker = ": No such file or directory"
    if text.endswith(marker):
        prefix = text[: -len(marker)]
        if prefix.startswith("sha256sum: "):
            prefix = prefix[len("sha256sum: "):]
        return "missing", prefix
    return None


def summarize_verify_lines(lines, failure_limit: int = 20) -> dict:
    """将流式行归一化为计数与最多 failure_limit 条失败样本。"""
    counts = {"ok": 0, "failed": 0, "missing": 0}
    failures: list[dict] = []
    for line in lines:
        parsed = classify_verify_line(str(line))
        if not parsed:
            continue
        kind, path = parsed
        counts[kind] += 1
        if kind in ("failed", "missing") and len(failures) < failure_limit:
            failures.append({"path": path, "reason": kind})
    return {
        "total": counts["ok"] + counts["failed"] + counts["missing"],
        **counts,
        "failures": failures,
    }


def verify_path(cfg: dict | None, state_dir: Path) -> tuple[Path, float]:
    server = (cfg or {}).get("server", {}) if isinstance(cfg, dict) else {}
    try:
        max_age = float(server.get("archive_integrity_max_age_hours", VERIFY_DEFAULT_MAX_AGE_HOURS))
    except (TypeError, ValueError):
        max_age = VERIFY_DEFAULT_MAX_AGE_HOURS
    return archive_dir(cfg, state_dir) / VERIFY_NAME, max_age


def load_archive_verify(cfg: dict | None, state_dir: Path) -> dict:
    """读取最近一次一致性校验结果；无记录/损坏返回 available=false 且不伪造。"""
    path, _ = verify_path(cfg, state_dir)
    if not path.is_file():
        return {"ok": True, "available": False, "message": "尚无归档一致性校验记录"}
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"ok": True, "available": False,
                "error": f"archive-verify.json 不可读或损坏：{exc.__class__.__name__}"}
    if not isinstance(obj, dict):
        return {"ok": True, "available": False, "error": "archive-verify.json 格式不符"}
    # API 顶层 `ok` 恒为布尔；结果文件里的 ok 计数暴露为 `ok_count`，避免与契约冲突。
    out = {"ok": True, "available": True}
    out.update({k: v for k, v in obj.items() if k != "ok"})
    out["ok_count"] = obj.get("ok", 0)
    return out


def verify_archive(cfg: dict, state_dir: Path) -> dict:
    """CLI 触发：流式运行 NAS 本机 `sha256sum -c sha256sums.txt`，只落盘摘要。"""
    import shlex
    import signal

    server = (cfg or {}).get("server", {}) if isinstance(cfg, dict) else {}
    host = server.get("archive_index_host", "unit-nas-01")
    remote_dir = str(server.get("archive_index_remote_dir",
                                 "/home/xiamingxing/backups/archive")).rstrip("/")
    path, _ = verify_path(cfg, state_dir)
    started = now_iso()
    t0 = time.monotonic()
    base_row = {
        "status": "running",
        "source": f"{host}:{remote_dir}/sha256sums.txt",
        "started_at": started,
        "finished_at": None,
        "duration_s": None,
        "total": 0,
        "ok": 0,
        "failed": 0,
        "missing": 0,
        "ok_boolean": False,
        "sha256sums_sha256": None,
        "failures": [],
        "error": None,
    }

    def write_row(row: dict) -> None:
        _atomic_write(path, json.dumps(row, ensure_ascii=False, indent=2) + "\n")

    # 先取 sha256sums.txt 的哈希（小文件）并落盘 running 状态，便于中断后仍可观察进度。
    try:
        hash_proc = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", host,
             f"sha256sum {shlex.quote(remote_dir + '/sha256sums.txt')}"],
            capture_output=True, text=True, timeout=120,
        )
        if hash_proc.returncode == 0 and hash_proc.stdout.strip():
            base_row["sha256sums_sha256"] = hash_proc.stdout.split()[0]
        else:
            base_row["error"] = (hash_proc.stderr or f"ssh exit {hash_proc.returncode}").strip()[:300]
    except (OSError, subprocess.TimeoutExpired) as exc:
        base_row["error"] = f"{exc.__class__.__name__}: {str(exc)[:200]}"
    write_row(base_row)

    counts = {"ok": 0, "failed": 0, "missing": 0}
    failures: list[dict] = []
    failure_limit = 20
    remote_cmd = (f"cd {shlex.quote(remote_dir)} && "
                  "(command -v stdbuf >/dev/null 2>&1 && stdbuf -oL sha256sum -c sha256sums.txt "
                  "|| sha256sum -c sha256sums.txt)")
    proc = None
    def _terminate(signum, frame):
        if proc is not None and proc.poll() is None:
            proc.terminate()
        raise KeyboardInterrupt()

    old_int = signal.signal(signal.SIGINT, _terminate)
    old_term = signal.signal(signal.SIGTERM, _terminate)
    try:
        proc = subprocess.Popen(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", host, remote_cmd],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1,
        )
        lines_seen = 0
        last_flush = time.monotonic()
        assert proc.stdout is not None
        for line in proc.stdout:
            parsed = classify_verify_line(line)
            if not parsed:
                continue
            kind, rel_path = parsed
            counts[kind] += 1
            lines_seen += 1
            if kind in ("failed", "missing") and len(failures) < failure_limit:
                failures.append({"path": rel_path, "reason": kind})
            now_m = time.monotonic()
            if lines_seen % 200 == 0 or now_m - last_flush >= 15:
                base_row.update({
                    "total": counts["ok"] + counts["failed"] + counts["missing"],
                    **counts,
                    "failures": failures,
                    "duration_s": round(now_m - t0, 2),
                })
                write_row(base_row)
                last_flush = now_m
        stderr = proc.stderr.read() if proc.stderr is not None else ""
        rc = proc.wait(timeout=60)
    except KeyboardInterrupt:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
        finished = now_iso()
        base_row.update({
            "status": "interrupted", "finished_at": finished,
            "duration_s": round(time.monotonic() - t0, 2),
            "total": counts["ok"] + counts["failed"] + counts["missing"],
            **counts, "failures": failures, "ok_boolean": False,
            "error": "interrupted",
        })
        write_row(base_row)
        return base_row
    except (OSError, subprocess.TimeoutExpired) as exc:
        stderr = ""
        rc = None
        base_row["error"] = f"{exc.__class__.__name__}: {str(exc)[:200]}"
    finally:
        signal.signal(signal.SIGINT, old_int)
        signal.signal(signal.SIGTERM, old_term)

    finished = now_iso()
    duration = round(time.monotonic() - t0, 2)
    total = counts["ok"] + counts["failed"] + counts["missing"]
    if rc is None:
        status = "error"
    else:
        status = "completed" if rc in (0, 1) else "error"
        if rc not in (0, 1):
            base_row["error"] = " | ".join(x for x in [
                base_row.get("error"), (stderr or f"ssh exit {rc}").strip()[:300]
            ] if x)
    base_row.update({
        "status": status,
        "finished_at": finished,
        "duration_s": duration,
        "total": total,
        **counts,
        "ok_boolean": bool(status == "completed" and total > 0 and counts["failed"] == 0
                           and counts["missing"] == 0 and not base_row.get("error")),
        "failures": failures,
        "exit_code": rc,
    })
    write_row(base_row)
    return base_row
