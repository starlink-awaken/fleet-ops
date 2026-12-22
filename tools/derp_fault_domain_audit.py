#!/opt/homebrew/bin/python3.13
"""只读审计 DERP region 是否共享同一故障域。

默认只输出读数。审计同时检查端点、物理域、供应商和 ASN。缺少这些
元数据时输出 ``UNJUDGEABLE`` 信息，避免把资料不完整误报成安全。
这个工具不读取控制面、不修改配置，也不执行任何切换动作。
"""
from __future__ import annotations

import argparse
import json
import sys
import tomllib
from collections import defaultdict
from pathlib import Path


DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "config" / "derp_map.toml"
DOMAIN_FIELDS = ("physical_domain", "provider", "asn")


class ConfigError(ValueError):
    """DERP 期望值配置不可判。"""


def load_regions(path: str | Path) -> list[dict]:
    p = Path(path)
    try:
        data = tomllib.loads(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"无法读取 DERP 配置 {p}: {exc}") from exc
    rows = data.get("region")
    if not isinstance(rows, list) or not rows:
        raise ConfigError(f"DERP 配置没有 [[region]]: {p}")
    out = []
    for row in rows:
        if not isinstance(row, dict):
            raise ConfigError(f"DERP region 不是对象: {row!r}")
        rid = row.get("region_id")
        hostname = row.get("hostname")
        port = row.get("port")
        if isinstance(rid, bool) or not isinstance(rid, int):
            raise ConfigError(f"region_id 必须是整数: {row!r}")
        if not isinstance(hostname, str) or not hostname.strip():
            raise ConfigError(f"hostname 必须是非空字符串: {row!r}")
        if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
            raise ConfigError(f"port 必须是 1..65535 整数: {row!r}")
        metadata: dict[str, str | None] = {}
        for field in ("physical_domain", "provider"):
            value = row.get(field)
            if value is None or (isinstance(value, str) and not value.strip()):
                metadata[field] = None
            elif not isinstance(value, str):
                raise ConfigError(f"{field} 必须是字符串或缺省: {row!r}")
            else:
                metadata[field] = value.strip()
        asn = row.get("asn")
        if asn is None or (isinstance(asn, str) and not asn.strip()):
            metadata["asn"] = None
        elif isinstance(asn, bool) or not isinstance(asn, (int, str)):
            raise ConfigError(f"asn 必须是整数、字符串或缺省: {row!r}")
        else:
            metadata["asn"] = str(asn).strip()
        out.append({
            "region_id": rid,
            "code": str(row.get("code") or ""),
            "hostname": hostname,
            "port": port,
            "host_id": str(row.get("host_id") or "UNKNOWN"),
            **metadata,
        })
    return out


def audit(regions: list[dict]) -> dict:
    groups: dict[str, list[dict]] = defaultdict(list)
    for row in regions:
        groups[f"{row['hostname']}:{row['port']}"].append(row)
    shared = []
    for endpoint, rows in sorted(groups.items()):
        if len(rows) < 2:
            continue
        shared.append({
            "endpoint": endpoint,
            "regions": [r["region_id"] for r in rows],
            "host_ids": sorted({r["host_id"] for r in rows}),
        })
    shared_dimensions: dict[str, list[dict]] = {}
    for field in DOMAIN_FIELDS:
        groups_by_value: dict[str, list[dict]] = defaultdict(list)
        for row in regions:
            value = row.get(field)
            if value is None or str(value).strip().upper() in {"", "UNKNOWN", "N/A", "NULL"}:
                continue
            groups_by_value[str(value).strip()].append(row)
        shared_for_field = []
        for value, rows in sorted(groups_by_value.items()):
            if len(rows) < 2:
                continue
            shared_for_field.append({
                "value": value,
                "regions": [r["region_id"] for r in rows],
                "host_ids": sorted({str(r.get("host_id") or "UNKNOWN") for r in rows}),
            })
        shared_dimensions[field] = shared_for_field

    unjudgeable = []
    for row in regions:
        missing = [field for field in DOMAIN_FIELDS if not row.get(field)]
        if missing:
            unjudgeable.append({"region_id": row["region_id"], "missing_fields": missing})

    shared_identity = [
        {"dimension": field, **item}
        for field, items in shared_dimensions.items()
        for item in items
    ]
    if shared or shared_identity:
        verdict = "REVIEW_REQUIRED"
    elif unjudgeable:
        verdict = "UNJUDGEABLE"
    else:
        verdict = "OK"
    return {
        "schema_version": 2,
        "region_count": len(regions),
        "shared_fault_domains": shared,
        "shared_physical_domains": shared_dimensions["physical_domain"],
        "shared_provider_domains": shared_dimensions["provider"],
        "shared_asn_domains": shared_dimensions["asn"],
        "shared_identity_domains": shared_identity,
        "unjudgeable": unjudgeable,
        "verdict": verdict,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="只读审计 DERP region 共享故障域")
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--fail-on-shared", action="store_true")
    ap.add_argument("--fail-on-unjudgeable", action="store_true")
    args = ap.parse_args(argv)
    try:
        result = audit(load_regions(args.config))
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"DERP regions={result['region_count']} verdict={result['verdict']}")
        for item in result["shared_fault_domains"]:
            print(f"SHARED {item['endpoint']} regions={item['regions']} hosts={item['host_ids']}")
        for item in result["shared_identity_domains"]:
            print(f"SHARED {item['dimension']}={item['value']} regions={item['regions']}")
        for item in result["unjudgeable"]:
            print(f"UNJUDGEABLE region={item['region_id']} missing={item['missing_fields']}")
    if args.fail_on_shared and (result["shared_fault_domains"] or result["shared_identity_domains"]):
        return 2
    if args.fail_on_unjudgeable and result["unjudgeable"]:
        return 4
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
