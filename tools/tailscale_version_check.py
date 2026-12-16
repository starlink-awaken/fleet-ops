#!/usr/bin/env python3
"""语义化版本漂移检查 —— 比 `fleet:` 巡检更快的独立视角。

## 为什么需要（2026-12-14 实测）
`studio-01/fleet:tailscale-self-self` 曾以 `1.106.3 → 1.106.4` 的旧文案
持续 firing（count=566），而机器其实已升到 **1.106.5**。
升级完成后该告警**下一轮巡检就自动 resolved**，所以巡检器本身没错 ——
只是**采样周期长**，中间这段时间告警内容会滞后于事实。

⇒ 本工具提供**独立、即时**的版本视角：直接 `tailscale version` 逐机读，
不依赖任何告警状态，用来交叉验证告警里的版本说法是否还成立。

## 用法
    python3 tools/tailscale_version_check.py            # 全机
    python3 tools/tailscale_version_check.py --json
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _hosts() -> list[dict]:
    try:
        import tomllib
    except ModuleNotFoundError:  # py3.9
        import tomli as tomllib  # type: ignore
    cfg = tomllib.loads((REPO / "inventory/hosts.toml").read_text(encoding="utf-8"))
    out = []
    for h in cfg.get("host") or []:
        if h.get("status") != "active":
            continue
        if h.get("os") not in ("macos", "linux"):
            continue
        out.append(h)
    return out


def _version(host: dict) -> tuple[str, str]:
    """返回 (版本, 错误)。优先 tailnet_ip，失败退回 access_name。"""
    target = host.get("tailnet_ip") or host.get("access_name")
    if not target:
        return "", "no-target"
    # ssh_user 来自清单（云主机多用 root、net-01 用 ops）；
    # 缺省用当前登录名（macOS 机群统一 xiamingxing）。
    user = host.get("ssh_user") or "xiamingxing"
    for tgt in (target, host.get("access_name")):
        if not tgt:
            continue
        try:
            p = subprocess.run(
                ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
                 "-o", "StrictHostKeyChecking=accept-new",
                 f"{user}@{tgt}", "tailscale version 2>/dev/null | head -1"],
                capture_output=True, text=True, timeout=25, errors="replace")
            v = (p.stdout or "").strip().splitlines()
            if v:
                return v[0].strip(), ""
        except Exception as exc:  # noqa: BLE001
            err = type(exc).__name__
    return "", err if "err" in dir() else "unreachable"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    rows = []
    for h in _hosts():
        v, err = _version(h)
        rows.append({"host": h.get("access_name") or h.get("id"),
                     "version": v, "error": err})

    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0

    ok = [r for r in rows if r["version"]]
    bad = [r for r in rows if not r["version"]]
    print(f"=== Tailscale 版本（{len(ok)}/{len(rows)} 读到）===")
    from collections import Counter
    for ver, n in Counter(r["version"] for r in ok).most_common():
        print(f"  {ver:<22} {n} 台")
    if bad:
        print(f"\n  读不到（{len(bad)}）:")
        for r in bad:
            print(f"    {r['host']:<22} {r['error']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
