#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""derpMap 期望值 vs 本机生效值的一致性核对。

  derp_map_check.py [--json] [--config config/derp_map.toml] [--tailscale PATH]

读 config/derp_map.toml 的期望值, 与 `tailscale debug derp-map` 的生效值逐字段比对:
region 是否存在 / HostName / IPv4 / CertName。退出码 0 = 一致, 1 = 有漂移。

为什么要有它: 改控制台的 derpMap 以前要同批同步四处仓内文件, 漏一处就是静默漂移;
现在期望值只有一份(config/derp_map.toml), 漂移由本工具当场抓出来。

那四处(本工具只负责"期望值 ↔ 生效值", 不替它们改):
  - tools/derp_tls_check.py 的 DERP_ENDPOINTS(bd-bj 现为裸 IP + 裸 sha256, 无 "sha256-raw:" 前缀)
  - probes.d/derp_tcp.sh(拨的是 DNS 名 derp-bj2.fshwjw.top 与 derp.fshwjw.top)
  - inventory/hosts.toml 的 bd-bj notes
  - config/expiry.toml 的 derp-le-certs 条目
⇒ 控制台改完derpMap, 这四处 + 本文件要同批同步, 再跑本工具收口。
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "config" / "derp_map.toml"
DEFAULT_TAILSCALE = shutil.which("tailscale") or str(Path.home() / ".local/bin/tailscale")


def load_expected(path) -> list[dict]:
    """config/derp_map.toml → [{region_id, code, name, hostname, ipv4, cert_name, note}]。"""
    data = tomllib.loads(Path(path).read_text())
    out = []
    for row in data.get("region") or ():
        out.append({
            "region_id": int(row["region_id"]),
            "code": row.get("code", ""),
            "name": row.get("name", ""),
            "hostname": row.get("hostname", ""),
            "ipv4": row.get("ipv4", ""),
            "cert_name": row.get("cert_name", ""),
            "note": row.get("note", ""),
        })
    return out


def _nodes(effective: dict, region_id: int) -> list[dict]:
    regions = (effective or {}).get("Regions") or {}
    region = regions.get(str(region_id)) or {}
    return region.get("Nodes") or []


def compare(expected: list[dict], effective: dict) -> list[dict]:
    """期望值 vs 生效值 → 漂移列表[{region_id, field, expected, actual}]。"""
    drift: list[dict] = []
    for row in expected or ():
        rid = row["region_id"]
        nodes = _nodes(effective, rid)
        if not nodes:
            drift.append({"region_id": rid, "field": "region",
                          "expected": row.get("hostname", ""), "actual": "(缺失)"})
            continue
        node = nodes[0]
        for field, key in (("hostname", "HostName"), ("ipv4", "IPv4"), ("cert_name", "CertName")):
            want = row.get(field, "") or ""
            got = node.get(key, "") or ""
            if want != got:
                drift.append({"region_id": rid, "field": field, "expected": want, "actual": got})
    return drift


def effective_map(binary: str = DEFAULT_TAILSCALE, timeout: int = 15) -> dict:
    proc = subprocess.run([binary, "debug", "derp-map"], capture_output=True, text=True,
                          timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"tailscale debug derp-map 失败: {proc.stderr.strip()[:200]}")
    return json.loads(proc.stdout)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="derpMap 期望值 vs 生效值核对")
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    ap.add_argument("--tailscale", default=DEFAULT_TAILSCALE)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    expected = load_expected(args.config)
    try:
        effective = effective_map(args.tailscale)
    except (OSError, subprocess.SubprocessError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"读取生效 derp-map 失败: {exc}", file=sys.stderr)
        return 2

    drift = compare(expected, effective)
    if args.json:
        print(json.dumps({"drift": drift, "ok": not drift}, ensure_ascii=False, indent=2))
    else:
        for row in expected:
            rid = row["region_id"]
            if any(d["region_id"] == rid for d in drift):
                print(f"DRIFT {rid} {row.get('code', '')} {row['hostname']}")
            else:
                print(f"OK    {rid} {row.get('code', '')} {row['hostname']}")
        for item in drift:
            print(f"  · region {item['region_id']} 字段 {item['field']}: "
                  f"期望 {item['expected']!r} / 实际 {item['actual']!r}")
    return 1 if drift else 0


if __name__ == "__main__":
    raise SystemExit(main())
