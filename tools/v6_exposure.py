#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""IPv6 入站暴露检查:从外部探测点连家里机器的全局 v6 地址,发现任何开放端口就告警。

  v6_exposure.py [--notify]           读 state.json 里的 v6_addr 逐台检查
  v6_exposure.py --addr studio-01=ADDR  手工指定地址(state.json 里没有时)
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time

import notify
from fleetlib import CONFIG, load_inventory, load_toml, state_dir
from collect import ssh_name_resolves

# 在探测点上运行:第一个参数是地址,其余是端口。只做 TCP 连接,不发数据。
SCRIPT = r"""
addr=$1; shift
tmp=$(mktemp -d)
# 并行探测:被防火墙 DROP 的端口每个要等满 4 秒,串行会很慢
for p in "$@"; do
  ( if timeout 4 bash -c "echo > /dev/tcp/$addr/$p" 2>/dev/null; then echo open > "$tmp/$p"; else echo closed > "$tmp/$p"; fi ) &
done
wait
for p in "$@"; do echo "$p=$(cat "$tmp/$p")"; done
rm -rf "$tmp"
"""
ADDR_RE = re.compile(r"^[0-9a-fA-F:]+$")  # 只允许 v6 字面量,防止注入


def probe(vantage: str, addr: str, ports: list[int]) -> dict[int, str] | None:
    if not ADDR_RE.match(addr):
        raise ValueError(f"非法地址: {addr!r}")
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", vantage, "bash", "-s", "--",
           addr, *map(str, ports)]
    try:
        r = subprocess.run(cmd, input=SCRIPT, capture_output=True, text=True, timeout=120)
    except subprocess.SubprocessError:
        return None
    if r.returncode != 0:
        return None
    res = {}
    for line in r.stdout.splitlines():
        port, _, st = line.partition("=")
        if port.isdigit():
            res[int(port)] = st
    return res or None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--notify", action="store_true")
    ap.add_argument("--addr", action="append", default=[], metavar="ID=ADDR")
    a = ap.parse_args()

    cfg = load_toml(CONFIG / "exposure.toml")
    try:
        state = json.loads((state_dir() / "state.json").read_text())
    except (OSError, ValueError):
        state = {"hosts": {}}
    targets = {hid: h["v6_addr"] for hid, h in state["hosts"].items() if h.get("v6_addr")}
    targets.update(dict(x.split("=", 1) for x in a.addr))
    zones = {h["id"]: h["zone"] for h in load_inventory()}
    targets = {k: v for k, v in targets.items() if zones.get(k) in cfg["zones"]}

    vantages = [v for v in cfg["vantages"] if ssh_name_resolves(v)]
    if not vantages:
        print("本机 ssh 配置里没有任何探测点别名,无法检查(请在 mini/MBP 上运行)", file=sys.stderr)
        return 2
    if not targets:
        print("没有可检查的目标(state.json 里没有 v6_addr;先运行 collect.py,或用 --addr)", file=sys.stderr)
        return 2

    results: dict[str, dict[str, str]] = {}
    exposed = 0
    for hid, addr in sorted(targets.items()):
        merged: dict[str, str] = {}
        for v in vantages:
            r = probe(v, addr, cfg["ports"])
            if r is None:
                continue
            for port, st in r.items():
                # 任一探测点能连上就算开放
                if merged.get(str(port)) != "open":
                    merged[str(port)] = st
        results[hid] = merged
        opened = sorted(int(p) for p, s in merged.items() if s == "open")
        print(f"{hid:12} {'🔴 开放: ' + str(opened) if opened else '🛡 全部关闭'}  (探测点 {len(vantages)} 个, {len(merged)} 端口)")
        if opened:
            exposed += 1
            if a.notify:
                notify.send(hid, "v6-exposed", "crit", f"IPv6 入站端口对公网开放: {opened}")
        elif a.notify:
            notify.resolve(hid, "v6-exposed")

    (state_dir() / "v6_exposure.json").write_text(
        json.dumps({"ts": time.time(), "vantages": vantages, "results": results}, indent=2))
    return 1 if exposed else 0


if __name__ == "__main__":
    sys.exit(main())
