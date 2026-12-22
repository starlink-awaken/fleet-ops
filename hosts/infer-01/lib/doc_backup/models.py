"""模型库存（SSOT + 健康快照）只读适配。"""
from __future__ import annotations

import os
import re
from pathlib import Path

from .common import (
    DataUnavailable,
    InvalidQuery,
    mtime_iso,
    now_iso,
    parse_iso,
    parse_paging,
    parse_q,
    parse_sort,
    utc_now,
)

TIER_DEFS = [
    {"id": "cold_nas", "label": "冷备（NAS 外置盘）", "node": "unit-nas-01",
     "path": "/mnt/@usb/sdb/model-fleet-cold"},
    {"id": "warm_backup", "label": "温备（unit-mac-02）", "node": "unit-mac-02",
     "path": "/Volumes/SHAREDMODEL/lmstudio"},
    {"id": "warm_ready", "label": "暖备（unit-mac-04）", "node": "unit-mac-04",
     "path": "/Volumes/Model"},
    {"id": "hot_local", "label": "热备（各节点内盘）", "node": "多节点",
     "path": "~/.lmstudio/models"},
]
TIER_IDS = tuple(t["id"] for t in TIER_DEFS)
NODE_TO_TIER = {
    "unit-nas-01": "cold_nas",
    "unit-mac-02": "warm_backup",
    "unit-mac-04": "warm_ready",
}
HOST_TIER = {"unit-mac-01": "hot_local", "unit-mac-03": "hot_local", "mbp": "hot_local"}
SORT_FIELDS = ("name", "size_bytes", "updated_at")


def repo_root(cfg: dict | None) -> Path:
    server = (cfg or {}).get("server", {}) if isinstance(cfg, dict) else {}
    raw = server.get("fleet_ops_repo") or os.environ.get("DOC_BACKUP_FLEET_OPS_REPO") or "~/Project/fleet-ops"
    return Path(raw).expanduser()


def ssot_path(cfg: dict | None) -> Path:
    server = (cfg or {}).get("server", {}) if isinstance(cfg, dict) else {}
    raw = server.get("model_ssot_path")
    return Path(raw).expanduser() if raw else repo_root(cfg) / "tools" / "model_fleet" / "ssot" / "models-inventory.yaml"


def health_dir(cfg: dict | None) -> Path:
    server = (cfg or {}).get("server", {}) if isinstance(cfg, dict) else {}
    raw = server.get("model_health_dir")
    return Path(raw).expanduser() if raw else repo_root(cfg) / "evidence" / "model-fleet"


def _strip_comment(raw: str) -> str:
    return raw.split("#", 1)[0].strip()


def _parse_yaml_value(key: str, raw: str):
    value = _strip_comment(raw)
    if key == "bytes" or key == "files":
        try:
            return int(value)
        except ValueError:
            return None
    if key == "hosts":
        if value.startswith("[") and value.endswith("]"):
            inner = value[1:-1]
            return [p.strip().strip("'\"") for p in inner.split(",") if p.strip()]
        return [p.strip().strip("'\"") for p in value.split(",") if p.strip()]
    if value and value[0] in ("'", '"') and value[-1] == value[0]:
        return value[1:-1]
    return value


def parse_inventory_text(text: str) -> dict:
    version = None
    generated_at = None
    nodes: list[str] = []
    models: list[dict] = []
    section = None
    current = None
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if not raw[0].isspace():
            key, sep, rest = raw.partition(":")
            if not sep:
                continue
            key = key.strip()
            rest = rest.strip()
            if key == "version":
                try:
                    version = int(rest.split("#", 1)[0].strip())
                except ValueError:
                    version = None
            elif key == "generated_at":
                generated_at = rest.split("#", 1)[0].strip().strip("'\"")
            elif key == "nodes":
                section = "nodes"
            elif key == "models":
                section = "models"
            else:
                section = None
            current = None
            continue
        line = raw.strip()
        if section == "nodes":
            if line.startswith("- "):
                nodes.append(line[2:].strip().strip("'\""))
        elif section == "models":
            if line.startswith("- "):
                if current is not None:
                    models.append(current)
                current = {}
                rest = line[2:]
                if ":" in rest:
                    key, value = rest.split(":", 1)
                    k = key.strip()
                    if k in ("path", "bytes", "files", "hosts", "primary", "layer_suggestion", "notes"):
                        current[k] = _parse_yaml_value(k, value)
            elif current is not None and ":" in line:
                key, value = line.split(":", 1)
                k = key.strip()
                if k in ("path", "bytes", "files", "hosts", "primary", "layer_suggestion", "notes"):
                    current[k] = _parse_yaml_value(k, value)
    if current is not None:
        models.append(current)
    return {
        "version": version,
        "generated_at": generated_at,
        "nodes": nodes,
        "models": [m for m in models if m.get("path")],
    }


def _parse_health_file(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    ts = None
    m = re.search(r"health-(\d{8})T(\d{6})Z", path.name)
    if m:
        d, t = m.groups()
        ts = f"{d[:4]}-{d[4:6]}-{d[6:8]}T{t[:2]}:{t[2:4]}:{t[4:6]}Z"
    if not ts:
        ts = mtime_iso(path)
    nodes = []
    cold = None
    cold_total = None
    for line in text.splitlines():
        if "冷备完成度" in line:
            m2 = re.search(r"SSOT应备=(\d+)\s*/\s*NAS实有=(\d+).*?(OK|CHECK|FAIL)", line)
            if m2:
                cold = {
                    "expected": int(m2.group(1)),
                    "actual": int(m2.group(2)),
                    "status": {"OK": "ok", "CHECK": "degraded", "FAIL": "fail"}.get(m2.group(3), "unknown"),
                }
            continue
        m3 = re.match(r"^\s{2}([a-zA-Z0-9][\w.-]*)\s{2,}(.*)$", line)
        if not m3:
            continue
        node, rest = m3.groups()
        parts = [p.strip() for p in re.split(r"\s{2,}", rest.strip()) if p.strip()]
        if len(parts) < 2:
            continue
        token = parts[-1]
        if token not in ("OK", "CHECK", "FAIL", "UNKNOWN"):
            continue
        status = {"OK": "ok", "CHECK": "degraded", "FAIL": "fail"}.get(token, "unknown")
        fields = " · ".join(parts[:-1])
        nodes.append({
            "id": node,
            "role": NODE_TO_TIER.get(node, "hot_local"),
            "status": status,
            "checked_at": ts,
            "summary": fields,
        })
    return {"generated_at": ts, "nodes": nodes, "cold": cold, "source": path.name}


def load_health(cfg: dict | None) -> dict:
    directory = health_dir(cfg)
    if not directory.is_dir():
        return {"generated_at": None, "nodes": [], "cold": None, "source": None}
    files = sorted(directory.glob("health-*"), key=lambda p: p.stat().st_mtime, reverse=True)
    for path in files:
        if not path.is_file():
            continue
        try:
            return _parse_health_file(path)
        except OSError:
            continue
    return {"generated_at": None, "nodes": [], "cold": None, "source": None}


def load_models(cfg: dict | None) -> dict:
    path = ssot_path(cfg)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise DataUnavailable(f"模型清单 SSOT 不可读：{path}（{exc.__class__.__name__}）") from None
    inv = parse_inventory_text(text)
    if not inv["models"]:
        raise DataUnavailable(f"模型清单 SSOT 解析为空：{path}")
    health = load_health(cfg)
    server = (cfg or {}).get("server", {}) if isinstance(cfg, dict) else {}
    health_max_age_h = float(server.get("model_health_max_age_hours", 48))
    health_age_h = None
    health_freshness = "unknown"
    hdt = parse_iso(health.get("generated_at"))
    if hdt is not None:
        health_age_h = round(max(0.0, (utc_now() - hdt).total_seconds() / 3600.0), 2)
        health_freshness = "stale" if health_age_h > health_max_age_h else "current"
    node_status = {n["id"]: n["status"] for n in health["nodes"]}
    node_rows = {n["id"]: n for n in health["nodes"]}

    # 统一节点列表：SSOT nodes + 健康快照 nodes + 层级内置节点
    node_ids: list[str] = []
    for nid in list(inv["nodes"]) + list(node_rows) + [t["node"] for t in TIER_DEFS if t["id"] != "hot_local"]:
        if nid not in node_ids:
            node_ids.append(nid)
    nodes = []
    for nid in node_ids:
        row = node_rows.get(nid)
        if row:
            nodes.append({
                "id": nid,
                "role": NODE_TO_TIER.get(nid, "hot_local"),
                "status": row["status"],
                "checked_at": row.get("checked_at"),
                "summary": row.get("summary") or "",
            })
        else:
            status = "unknown"
            summary = ""
            if nid == "unit-nas-01" and health.get("cold"):
                status = health["cold"]["status"]
                summary = f"SSOT应备={health['cold']['expected']} · NAS实有={health['cold']['actual']}"
            nodes.append({
                "id": nid,
                "role": NODE_TO_TIER.get(nid, "hot_local"),
                "status": status,
                "checked_at": health.get("generated_at"),
                "summary": summary,
            })

    tiers = []
    for td in TIER_DEFS:
        if td["id"] in ("cold_nas", "warm_backup", "warm_ready"):
            node = td["node"]
            status = node_status.get(node, "unknown")
            if td["id"] == "cold_nas" and health.get("cold"):
                status = health["cold"]["status"]
        else:
            statuses = [s for n, s in node_status.items() if NODE_TO_TIER.get(n, "hot_local") == "hot_local"]
            if any(s == "fail" for s in statuses):
                status = "fail"
            elif statuses and all(s == "ok" for s in statuses):
                status = "ok"
            elif statuses:
                status = "degraded"
            else:
                status = "unknown"
        tiers.append({**td, "status": status})

    items = []
    for m in inv["models"]:
        rel_path = str(m.get("path"))
        hosts = m.get("hosts") or []
        if not isinstance(hosts, list):
            hosts = []
        present_tiers = sorted({NODE_TO_TIER.get(h, "hot_local") for h in hosts},
                               key=TIER_IDS.index)
        primary = m.get("primary")
        tier = (NODE_TO_TIER.get(primary) if primary in NODE_TO_TIER
                else (HOST_TIER.get(primary) if primary in HOST_TIER else None))
        if tier is None:
            tier = present_tiers[0] if present_tiers else "hot_local"
        statuses = [node_status.get(h, "unknown") for h in hosts] if health.get("nodes") else []
        if not statuses or all(s == "unknown" for s in statuses):
            status = "unknown"
        elif any(s == "fail" for s in statuses):
            status = "fail"
        elif all(s == "ok" for s in statuses):
            status = "healthy"
        elif any(s == "ok" for s in statuses):
            status = "degraded"
        else:
            status = "degraded"
        size = int(m.get("bytes") or 0)
        items.append({
            "id": rel_path,
            "name": Path(rel_path).name,
            "size_bytes": size,
            "size_display": _size_display(size),
            "tier": tier,
            "tiers": present_tiers,
            "nodes": hosts,
            "path": rel_path,
            "files": int(m.get("files") or 0),
            "primary": primary,
            "layer_suggestion": m.get("layer_suggestion"),
            "notes": m.get("notes") or "",
            "hosts": hosts,
            "status": status,
            "updated_at": inv.get("generated_at"),
        })

    for td in tiers:
        matched = [it for it in items if td["id"] in it["tiers"] or it["tier"] == td["id"]]
        tier_bytes = sum(it["size_bytes"] for it in matched)
        td.update({
            "model_count": len(matched),
            "size_bytes": tier_bytes,
            "size_display": _size_display(tier_bytes),
            "files": sum(it["files"] for it in matched),
        })

    total_bytes = sum(i["size_bytes"] for i in items)
    summary = {
        "model_count": len(items),
        "total_size_bytes": total_bytes,
        "total_size_display": f"{round(total_bytes / (1024 ** 3))}G",
        "tiers": list(TIER_IDS),
        "health_generated_at": health.get("generated_at"),
        "health_freshness": health_freshness,
        "health_age_hours": health_age_h,
        "health_max_age_hours": health_max_age_h,
    }
    return {
        "summary": summary,
        "tiers": tiers,
        "nodes": nodes,
        "items": items,
        "health": health,
        "inventory_generated_at": inv.get("generated_at"),
    }


def _size_display(size: int) -> str:
    value = float(size)
    for label, unit in (("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024)):
        if value >= unit:
            return f"{value / unit:.2f} {label}"
    return f"{int(value)} B"


def _sort_key(item: dict, field: str):
    if field == "name":
        return item["name"].lower()
    if field == "size_bytes":
        return item.get("size_bytes") or 0
    # updated_at 对同一清单的所有模型相同；次要键用路径保证稳定排序
    return (item.get("updated_at") or "", item.get("path") or "")


def api_models(cfg: dict, state_dir: Path, params: dict | None) -> dict:
    params = params or {}
    data = load_models(cfg)
    q = parse_q(params)
    tier = ((params.get("tier") or [""])[0] or "").strip()
    node = ((params.get("node") or [""])[0] or "").strip()
    status_filter = ((params.get("status") or [""])[0] or "").strip().lower()
    sort = parse_sort(params, SORT_FIELDS, "name",
                      aliases={"size": "size_bytes", "bytes": "size_bytes", "updated": "updated_at"})
    limit, offset, page = parse_paging(params)

    items = data["items"]
    if q:
        ql = q.lower()
        items = [
            it for it in items
            if ql in it["path"].lower() or ql in it["name"].lower()
            or any(ql in str(h).lower() for h in it["nodes"])
        ]
    if tier:
        items = [it for it in items if tier in (it.get("tiers") or []) or it.get("tier") == tier]
    if node:
        items = [it for it in items if node in (it.get("nodes") or [])]
    if status_filter:
        items = [it for it in items if (it.get("status") or "").lower() == status_filter]

    reverse = sort.startswith("-")
    field = sort[1:] if reverse else sort
    items = sorted(items, key=lambda it: _sort_key(it, field), reverse=reverse)
    total = len(items)
    page_items = items[offset:offset + limit]
    return {
        "ok": True,
        "generated_at": now_iso(),
        "summary": data["summary"],
        "tiers": data["tiers"],
        "nodes": data["nodes"],
        "total": total,
        "limit": limit,
        "offset": offset,
        "page": page,
        "sort": sort,
        "items": page_items,
    }
