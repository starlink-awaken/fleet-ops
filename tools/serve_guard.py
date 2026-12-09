#!/usr/bin/env python3
"""运维中枢 - Tailscale Serve 配置自愈检查。

Serve 配置保存在 tailscaled 的运行时状态里, tailscaled 重启/升级/状态重建后可能丢失,
导致中枢在 tailnet 内失联。本脚本在每个调度周期被调用:

  1. 读取当前 serve 状态;
  2. 与期望清单逐项比对 (端口 + 代理目标);
  3. 缺失或漂移时用 `tailscale serve --bg --http=<port> <target>` 幂等重建;
  4. 重建后再次核验; 仍失败则以非零退出码上报, 由调度层告警。

只读优先: 状态正常时不写任何配置, 不产生任何副作用。

用法:
    python3 tools/serve_guard.py            # 检查 + 自愈
    python3 tools/serve_guard.py --check    # 只检查, 不自愈(退出码非零表示需处理)
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

# 期望的 Serve 端点: 端口 -> 本地代理目标
EXPECTED: dict[int, str] = {
    3000: "http://127.0.0.1:3000",
    18633: "http://127.0.0.1:18633",
}

TS_BIN = "/opt/homebrew/bin/tailscale"
TS_SOCKET = "/var/run/tailscale.brew.sock"


def _ts(*args: str) -> tuple[int, str, str]:
    if not Path(TS_BIN).exists():
        return 127, "", f"{TS_BIN} not found"
    cmd = [TS_BIN, f"--socket={TS_SOCKET}", *args]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        return 124, "", "tailscale CLI timeout"
    return proc.returncode, proc.stdout, proc.stderr


def current_web_config() -> dict:
    """返回当前 serve 的 Web 端点配置。"""
    rc, out, err = _ts("serve", "status", "--json")
    if rc != 0:
        return {}
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return {}


def _flatten_targets(data: dict) -> dict[int, str]:
    """从 serve --json 中提取 端口 -> Proxy 目标。"""
    found: dict[int, str] = {}
    for key, handlers in (data.get("Web") or {}).items():
        # key 形如 "host.example.ts.net:3000"
        if ":" not in key:
            continue
        try:
            port = int(key.rsplit(":", 1)[1])
        except ValueError:
            continue
        proxy = (handlers.get("Handlers") or {}).get("/", {}).get("Proxy")
        if proxy:
            found[port] = proxy
    return found


def missing_ports(actual: dict[int, str]) -> list[int]:
    return [p for p, target in EXPECTED.items() if actual.get(p) != target]


def apply_serve(port: int, target: str) -> bool:
    rc, _out, err = _ts("serve", "--bg", f"--http={port}", target)
    if rc != 0:
        print(f"[FAIL] serve 下发失败 :{port} -> {target}: {err.strip()[:200]}", file=sys.stderr)
        return False
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="Tailscale Serve 配置自愈")
    parser.add_argument("--check", action="store_true", help="只检查不自愈")
    args = parser.parse_args()

    if not Path(TS_BIN).exists():
        print(f"[skip] {TS_BIN} 不存在, 非 brew tailscaled 节点", file=sys.stderr)
        return 0

    actual = _flatten_targets(current_web_config())
    gaps = missing_ports(actual)

    if not gaps:
        print(f"[ok] Serve 配置完整: " + ", ".join(f":{p}->{t}" for p, t in sorted(actual.items())))
        return 0

    print(f"[warn] Serve 配置缺失/漂移端口: {gaps}", file=sys.stderr)
    if args.check:
        return 1

    ok = True
    for port in gaps:
        target = EXPECTED[port]
        if apply_serve(port, target):
            print(f"[ok] 已重建 serve :{port} -> {target}")
        else:
            ok = False

    # 重建后核验
    after = _flatten_targets(current_web_config())
    still = missing_ports(after)
    if still:
        print(f"[FAIL] 重建后仍缺失: {still}", file=sys.stderr)
        return 1
    print("[ok] Serve 配置已恢复完整")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
