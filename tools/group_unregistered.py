#!/usr/bin/env python3
"""把 service-inventory 里的 UNREGISTERED 项按「是否像对外业务服务」自动分组。

目的：60+ 条原始清单无法直接决策，分组后创造者只需圈选即可。
判据是**保守的启发式**（宁可分错到"疑似内部"，也不要把内部服务误报成业务）：
  A 疑似对外业务：bind 为 native/wildcard 且不是系统进程/代理/临时端口
  B 疑似内部服务：loopback，或进程属代理/CLI 工具/系统
  C 临时端口：端口 >= 40000

用法：
    python3 tools/group_unregistered.py
    python3 tools/group_unregistered.py --json
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
from collections import defaultdict

STATE = pathlib.Path.home() / ".local/state/fleet-ops"
INV = STATE / "service-inventory.json"

# 视为内部/工具类，不建议登记为对外服务
INTERNAL_HINTS = (
    "clash", "mihomo", "proxy", "aistudio2api", "gemini-web2api", "codex",
    "opencode", "lmlink", "magpie-bun", "zed", "zed-", "cline", "lingxi",
    "omlx-router", "lb-worker", "wireguard", "pbs-api", "resctrl",
    "aetherforge", "decision", "embed", "lms", "ollama-env",
)


def classify(item: dict) -> str:
    port = item.get("port") or 0
    name = (item.get("name") or "").lower()
    proc = (item.get("process") or "").lower()
    via = item.get("exposed_via")
    if port >= 40000:
        return "C_临时端口"
    if via in (None, "loopback"):
        return "B_仅回环"
    for h in INTERNAL_HINTS:
        if h in name or h in proc:
            return "B_疑似内部"
    return "A_疑似对外业务"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    if not INV.exists():
        print(f"[FAIL] 先运行 tools/service_inventory.py --write 生成 {INV}", file=sys.stderr)
        return 2
    d = json.loads(INV.read_text(encoding="utf-8"))
    unreg = [r for r in (d.get("rows") or []) if r.get("status") == "UNREGISTERED"]

    groups: dict[str, list[dict]] = defaultdict(list)
    for r in unreg:
        groups[classify(r)].append(r)

    out = {
        "generated_from": str(INV),
        "generated_at": d.get("generated_at"),
        "total_unregistered": len(unreg),
        "groups": {k: len(v) for k, v in sorted(groups.items())},
        "detail": {k: sorted(v, key=lambda x: (x.get("node") or "", x.get("port") or 0))
                   for k, v in sorted(groups.items())},
    }

    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    print(f"=== 未登记服务分组（共 {len(unreg)} 项）===")
    for g, n in out["groups"].items():
        print(f"  {g:16s} {n}")

    a = groups.get("A_疑似对外业务") or []
    print(f"\n=== A 组：疑似对外业务（{len(a)} 项，需要你决定是否登记）===")
    by_node = defaultdict(list)
    for r in a:
        by_node[r.get("node")].append(r)
    for node in sorted(by_node, key=lambda x: str(x)):
        print(f"  [{node}]")
        for r in sorted(by_node[node], key=lambda x: x.get("port") or 0):
            print(f"    :{r.get('port'):<6} {str(r.get('name') or ''):<22} "
                  f"{str(r.get('process') or '')[:20]:<22} via={r.get('exposed_via')}")

    b = groups.get("B_疑似内部") or []
    if b:
        print(f"\n=== B 组：疑似内部/工具（{len(b)} 项，默认不登记）===")
        names = sorted({str(r.get("name") or "") for r in b})
        print("  " + " ".join(names))
    c = groups.get("C_临时端口") or []
    if c:
        print(f"\n=== C 组：临时端口（{len(c)} 项，不登记）===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
