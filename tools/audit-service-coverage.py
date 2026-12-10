#!/usr/bin/env python3
"""服务注册覆盖对账：inventory/hosts.toml（端口事实） ↔ 服务注册表（暴露策略）。

## 为什么需要它

L4 规划里「服务注册仅覆盖 8/36 台」听上去像缺口，但**多数节点本就没有对外服务**。
为数字好看而乱登记会污染注册表；反过来，真的有对外服务却没登记的才是真缺口。
本脚本把这件事从"感觉"变成"判定表"。

## 判定规则（不猜，只按数据分类）

对每个 inventory endpoint：

| 条件 | 分类 | 含义 |
|---|---|---|
| (host, port) 在注册表里 | `registered` | 已登记，附 expose 值 |
| 未登记 且 bind 是 100.x | `native_unregistered` | 已直接绑 tailnet IP，属"应登记未登记"**真缺口** |
| 未登记 且 bind 是 127.0.0.1 | `loopback_unregistered` | 只绑回环；**需人工判定**是否应对外 |
| 未登记 且 bind 是 0.0.0.0 / 空 | `wildcard_unregistered` | 监听所有地址；**需人工判定**（可能已暴露到 LAN） |
| status != active | `inactive` | 不计入覆盖 |

**脚本只判定，不写任何配置**。补登记是人工动作。

## 用法

    python3 tools/audit-service-coverage.py            # 汇总 + 缺口清单
    python3 tools/audit-service-coverage.py --all      # 附全量明细
    python3 tools/audit-service-coverage.py --json     # 机器可读
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:
    try:
        import tomli as tomllib  # type: ignore
    except ModuleNotFoundError:
        tomllib = None  # type: ignore

REPO = Path(__file__).resolve().parent.parent
HOSTS = REPO / "inventory" / "hosts.toml"
REGISTRY = REPO / "config" / "tailscale-service-registry.toml"


def _load(path: Path) -> dict:
    if tomllib is None or not path.exists():
        return {}
    return tomllib.loads(path.read_text(encoding="utf-8"))


def classify(ep: dict, registry_pairs: dict[tuple[str, int], str]) -> tuple[str, str]:
    host = ep.get("host", "")
    port = ep.get("port")
    if ep.get("status") and ep.get("status") != "active":
        return "inactive", "status 非 active"
    if (host, port) in registry_pairs:
        return "registered", f"expose={registry_pairs[(host, port)]}"
    bind = str(ep.get("bind") or "")
    if bind.startswith("100."):
        return "native_unregistered", f"bind={bind}（已绑 tailnet IP，应登记）"
    if bind in ("127.0.0.1", "localhost", "::1"):
        return "loopback_unregistered", f"bind={bind}（仅回环，需判定是否对外）"
    if bind in ("", "0.0.0.0", "*", "::"):
        return "wildcard_unregistered", f"bind={bind or '(未声明)'}（监听所有地址，需判定）"
    return "unknown_bind", f"bind={bind}"


# 不构成"对外服务"的端点特征（按服务名）。判定依据写在这里，便于复核与修改。
# 这是**建议**，不是自动排除——最终由属主确认。
NOT_A_SERVICE = {
    "ssh": "管理通道（不是业务服务）",
    "wireguard": "VPN 端口（不属 HTTP 服务）",
    "clash-meta": "本地代理（敏感，不应对外）",
    "clash-dist-serve": "代理分发（敏感，不应对外）",
    "lb-worker": "内部负载均衡（集群内部）",
    "pbs-api": "备份系统 API（内部）",
}


def suggest(ep: dict) -> str:
    svc = str(ep.get("service") or "")
    for key, why in NOT_A_SERVICE.items():
        if key in svc:
            return f"不登记：{why}"
    if svc == "coredns":
        return "特殊：DNS 非 HTTP，建议用 TCP 探活而非服务注册"
    return "建议登记（业务服务）"


def main() -> int:
    ap = argparse.ArgumentParser(description="服务注册覆盖对账")
    ap.add_argument("--all", action="store_true", help="打印全量明细")
    ap.add_argument("--json", action="store_true", help="机器可读输出")
    args = ap.parse_args()

    hosts_cfg = _load(HOSTS)
    reg_cfg = _load(REGISTRY)
    if not hosts_cfg:
        print(f"[UNUSABLE] 无法读取 {HOSTS}（tomllib 缺失或文件不存在）", file=sys.stderr)
        return 2

    # 注册表索引： (host, local_port) -> expose
    registry_pairs: dict[tuple[str, int], str] = {}
    for s in reg_cfg.get("service", []):
        registry_pairs[(s.get("host"), s.get("local_port"))] = s.get("expose", "?")

    endpoints = hosts_cfg.get("endpoint", [])
    hosts = hosts_cfg.get("host", [])

    buckets: dict[str, list[dict]] = {}
    rows = []
    for ep in endpoints:
        cat, why = classify(ep, registry_pairs)
        row = {
            "id": ep.get("id"),
            "host": ep.get("host"),
            "port": ep.get("port"),
            "service": ep.get("service"),
            "bind": ep.get("bind"),
            "category": cat,
            "why": why,
        }
        rows.append(row)
        buckets.setdefault(cat, []).append(row)

    # 富化 host 名与 tier
    host_meta = {h.get("id"): h for h in hosts}
    for r in rows:
        m = host_meta.get(r["host"]) or {}
        r["access_name"] = m.get("access_name")
        r["tier"] = m.get("tier")

    summary = {k: len(v) for k, v in sorted(buckets.items())}
    gaps = buckets.get("native_unregistered", []) + buckets.get("wildcard_unregistered", [])

    if args.json:
        print(json.dumps({
            "hosts_total": len(hosts),
            "endpoints_total": len(endpoints),
            "registry_entries": len(registry_pairs),
            "summary": summary,
            "gaps": gaps,
            "rows": rows,
        }, ensure_ascii=False, indent=2))
        return 0

    print(f"=== 服务注册覆盖对账 ===")
    print(f"  主机 {len(hosts)} 台 | 端点 {len(endpoints)} 个 | 注册表 {len(registry_pairs)} 项")
    print(f"  已登记主机 {len({r['host'] for r in buckets.get('registered', [])})} 台")
    print()
    print("  分类统计：")
    for k, v in summary.items():
        print(f"    {k:24s} {v}")

    if gaps:
        print()
        print(f"  ⚠ 真缺口（{len(gaps)} 项，已绑 tailnet IP 或监听所有地址却未登记）：")
        for r in gaps:
            s = suggest({"service": r["service"]})
            print(f"    {r['host']:18s} :{r['port']:<6} {r['service'] or '':22s} {s}")
    else:
        print()
        print("  ✓ 无「已绑定却未登记」的真缺口")

    loop = buckets.get("loopback_unregistered", [])
    if loop:
        print()
        print(f"  待判定（{len(loop)} 项，仅绑回环；由属主决定是否对外）：")
        if args.all:
            for r in loop:
                print(f"    {r['host']:20s} :{r['port']:<6} {r['service'] or '':24s} {r['why']}")
        else:
            by_host: dict[str, int] = {}
            for r in loop:
                by_host[r["host"]] = by_host.get(r["host"], 0) + 1
            for h, n in sorted(by_host.items()):
                print(f"    {h:20s} {n} 个端点")
            print("    （加 --all 看明细）")

    if args.all:
        print()
        print("  === 全量明细 ===")
        for r in sorted(rows, key=lambda x: (x["host"], x["port"] or 0)):
            print(f"    {r['category']:22s} {r['host']:20s} :{r['port']:<6} {r['service'] or ''}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
