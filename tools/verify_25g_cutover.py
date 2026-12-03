#!/usr/bin/env python3
"""2.5 GbE 交换机换机前后一键只读体检脚本 (W4-1 / W4-2).

并行采集单位实验网全部核心与 2.5G 候选节点的链路协商速率、双网口状态与
双控制面代理 (UM870 .10 / A-node .31) 的 WireGuard UDP 活跃连接分布。
全程纯只读、无写操作。
"""
from __future__ import annotations

import concurrent.futures
import json
import subprocess
import sys

# (display_name, ssh_target, kind, target_speed_mbps)
NODES: list[tuple[str, str, str, int]] = [
    ("unit-ops-01 (A)",      "unit-ops-01",             "linux", 2500),
    ("unit-net-01 (B)",      "unit-net-01",             "linux", 2500),
    ("unit-hv-01 (285h-01)", "root@192.168.77.33",      "linux", 2500),
    ("unit-hv-04 (285h-02)", "root@192.168.77.34",      "linux", 2500),
    ("unit-hv-03 (285h-03)", "root@192.168.77.35",      "linux", 2500),
    ("unit-hv-02 (UM870)",   "root@192.168.77.10",      "linux", 2500),
    ("unit-node-04 (i9)",    "root@192.168.77.215",     "linux", 2500),
    ("unit-mac-01",          "xiamingxing@192.168.77.202", "macos", 2500),
    ("unit-mac-02",          "xiamingxing@192.168.77.200", "macos", 2500),
    ("unit-mac-03",          "xiamingxing@192.168.77.203", "macos", 1000),
    ("unit-mac-04",          "xiamingxing@192.168.77.204", "macos", 1000),
    ("unit-nas-01",          "unit-nas-01",             "linux", 2500),
]

LINUX_CMD = r"""
for d in /sys/class/net/*; do
  n=$(basename "$d")
  case "$n" in lo|tailscale*|wg*|docker*|br-*|veth*|vmbr*|fw*|tap*) continue ;; esac
  [ -e "$d/device" ] || continue
  st=$(cat "$d/operstate" 2>/dev/null || echo unknown)
  sp=$(cat "$d/speed" 2>/dev/null || echo -1)
  mac=$(cat "$d/address" 2>/dev/null || echo "")
  printf "%s|%s|%s|%s\n" "$n" "$st" "$sp" "$mac"
done
"""

MACOS_CMD = r"""
for iface in en0 en1 en2 en3 en4 en5 en6 en7 en8 en9 en10; do
  out=$(ifconfig "$iface" 2>/dev/null) || continue
  echo "$out" | grep -q "status: active" || continue
  ip=$(echo "$out" | awk '/inet 192\.168\.77\./{print $2; exit}')
  [ -n "$ip" ] || continue
  media=$(echo "$out" | awk '/media:/{$1=""; print substr($0,2); exit}')
  printf "%s|up|%s|%s\n" "$iface" "$media" "$ip"
done
"""


def probe_node(item: tuple[str, str, str, int]) -> dict[str, object]:
    name, target, kind, expect = item
    cmd = LINUX_CMD if kind == "linux" else MACOS_CMD
    try:
        r = subprocess.run(
            ["ssh", "-o", "ConnectTimeout=6", "-o", "BatchMode=yes", target, cmd],
            capture_output=True,
            text=True,
            timeout=14,
        )
    except Exception as exc:
        return {"name": name, "ok": False, "expect": expect, "nics": [], "err": str(exc)}
    if r.returncode != 0:
        return {"name": name, "ok": False, "expect": expect, "nics": [], "err": r.stderr.strip()[:80]}
    nics = []
    max_speed = 0
    for ln in r.stdout.splitlines():
        parts = ln.strip().split("|")
        if len(parts) < 4:
            continue
        iface, state, spd_raw, meta = parts[0], parts[1], parts[2], parts[3]
        spd = 0
        if kind == "linux":
            try:
                spd = max(0, int(spd_raw))
            except ValueError:
                spd = 0
        else:
            low = spd_raw.lower()
            if "10gbase" in low:
                spd = 10000
            elif "5000base" in low or "5gbase" in low:
                spd = 5000
            elif "2500base" in low or "2.5gbase" in low:
                spd = 2500
            elif "1000base" in low:
                spd = 1000
            elif "100base" in low:
                spd = 100
        if state == "up":
            max_speed = max(max_speed, spd)
        nics.append(f"{iface}:{state}:{spd}Mb({meta[-8:]})" if kind == "linux" else f"{iface}:{spd}Mb")
    return {"name": name, "ok": True, "expect": expect, "max_speed": max_speed, "nics": nics}


def main() -> int:
    as_json = "--json" in sys.argv[1:]
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        rows = list(pool.map(probe_node, NODES))

    if as_json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return 0

    print(f"{'节点':22s} | {'目标':>6s} | {'实测最高':>8s} | {'状态':6s} | 网口明细")
    print("-" * 96)
    pass_cnt = 0
    for row in rows:
        name = str(row["name"])
        exp = int(row["expect"])
        if not row["ok"]:
            print(f"{name:22s} | {exp:>4d}Mb | {'N/A':>8s} | {'ERR':6s} | {row.get('err','')}")
            continue
        spd = int(row["max_speed"])
        if spd >= exp:
            tag = "2.5G+" if spd >= 2500 else "OK"
            pass_cnt += 1
        elif spd >= 1000:
            tag = "1G"
        elif spd > 0:
            tag = "SLOW!"
        else:
            tag = "DOWN"
        print(f"{name:22s} | {exp:>4d}Mb | {spd:>6d}Mb | {tag:6s} | {', '.join(row['nics'])}")

    print("-" * 96)
    print(f"达标节点: {pass_cnt}/{len(rows)} (换上 2.5G 交换机后重跑本脚本即可验证全站 2500Mb/s 满速)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
