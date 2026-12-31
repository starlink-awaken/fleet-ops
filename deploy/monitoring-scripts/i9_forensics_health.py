#!/usr/bin/env python3
"""i9（unit-node-04）journal 取证链健康检查：转发端（i9）+ 接收端（LXC genesis-obs-01）+ 新鲜度。

用法：
    python3 tools/i9_forensics_health.py            # 人类可读
    python3 tools/i9_forensics_health.py --json     # 机器可读
    python3 tools/i9_forensics_health.py --json >> $HOME/.local/state/fleet-ops/i9-forensics-health.jsonl
    python3 tools/i9_forensics_health.py --repair            # 服务非 active 时重启一次并复核

口径：
  - i9 在线时：转发端 service 必须 active+enabled，接收端必须 active+enabled，且落盘最后一条距今 < stale_sec。
  - i9 已掉线/无法 SSH 时：不算 ok，但照常在结果里给出 LXC 最后收到的时间（供事后判断取证中断点）。
  - 传输回退（MBP 离开办公 LAN 时自动生效）：i9 主地址失败回退 `I9_FALLBACK_HOSTS`（默认 tailnet
    `100.99.19.109`）；LXC 依次尝试 PVE `pct exec` → LXC tailnet 直连（`100.108.26.53`）→ 经 mac-03 `nc` 代理到 PVE。
    结果用 `i9_target` / `lxc_via` 如实记录实际走的通道。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import shlex

I9_HOST = os.environ.get("FLEET_I9_HOST", "192.168.77.215")
I9_FALLBACK_HOSTS = [x.strip() for x in os.environ.get("FLEET_I9_FALLBACK_HOSTS", "100.99.19.109").split(",") if x.strip()]
I9_KEY = os.path.expanduser(os.environ.get("FLEET_I9_KEY", "~/.ssh/id_ed25519_um870"))
PVE_HOST = os.environ.get("FLEET_PVE_HOST", "192.168.77.33")
LXC_FALLBACK_HOST = os.environ.get("FLEET_LXC_FALLBACK_HOST", "100.108.26.53")
LXC_KEY = os.path.expanduser(os.environ.get("FLEET_LXC_KEY", "~/.ssh/id_ed25519"))
MAC03_JUMP = os.environ.get("FLEET_MAC03_JUMP", "xiamingxing@100.93.88.38")
MAC03_PROXY_OPTS = ["-o", f"ProxyCommand=ssh -o BatchMode=yes {MAC03_JUMP} nc %h %p"]

I9_CMD = (
    "systemctl is-active i9-journal-forwarder.service; "
    "systemctl is-enabled i9-journal-forwarder.service; "
    "uptime -p"
)

LXC_PY = r"""import glob, json, time, subprocess
out = {"receiver_active": subprocess.run(["systemctl","is-active","i9-forensics-receiver.service"], capture_output=True, text=True).stdout.strip(),
       "receiver_enabled": subprocess.run(["systemctl","is-enabled","i9-forensics-receiver.service"], capture_output=True, text=True).stdout.strip(),
       "rows": 0, "last_line": "", "last_ts": None}
files = sorted(glob.glob("/opt/genesis/monitoring/i9-forensics/data/unit-node-04-*.jsonl"), reverse=True)
for fp in files[:2]:
    for line in open(fp, "r", encoding="utf-8", errors="replace"):
        line = line.strip()
        if not line:
            continue
        out["rows"] += 1
        out["last_line"] = line
try:
    if out["last_line"]:
        out["last_ts"] = json.loads(out["last_line"]).get("received_at")
except Exception:
    pass
print(json.dumps(out))"""

LXC_CMD_PCT = "pct exec 100 -- python3 -c " + shlex.quote(LXC_PY)
LXC_CMD_ON_LXC = "python3 -c " + shlex.quote(LXC_PY)


def _ssh(host: str, cmd: str, timeout: int = 25, key: str | None = None,
         extra_opts: list[str] | None = None) -> tuple[int, str]:
    proxy_part = list(extra_opts) if extra_opts is not None else ["-o", "ProxyCommand=none"]
    argv = (["ssh", "-F", "/dev/null"] + proxy_part + ["-o", "BatchMode=yes",
            "-o", "ConnectTimeout=8", "-i", key or I9_KEY, "-o", "IdentitiesOnly=yes",
            host, cmd])
    try:
        p = subprocess.run(argv, capture_output=True, text=True,
                           timeout=timeout, errors="replace")
        return p.returncode, p.stdout.strip()
    except Exception:
        return 1, ""


def _ssh_i9(cmd: str, timeout: int = 25) -> tuple[int, str, str]:
    dests = [I9_HOST] + [h for h in I9_FALLBACK_HOSTS if h != I9_HOST]
    last_rc, last_out = 1, ""
    for h in dests:
        rc, out = _ssh(f"root@{h}", cmd, timeout=timeout)
        if rc == 0 and out:
            return rc, out, f"root@{h}"
        last_rc, last_out = rc, out
    return last_rc, last_out, f"root@{dests[-1]}"


def _ssh_lxc(cmd_on_lxc: str, timeout: int = 30) -> tuple[int, str, str | None]:
    attempts = [
        ("pve-pct", f"root@{PVE_HOST}", "pct exec 100 -- " + cmd_on_lxc, {}),
        ("lxc-tailnet-direct", f"root@{LXC_FALLBACK_HOST}", cmd_on_lxc, {"key": LXC_KEY}),
        ("pve-via-mac03", f"root@{PVE_HOST}", "pct exec 100 -- " + cmd_on_lxc,
         {"extra_opts": MAC03_PROXY_OPTS}),
    ]
    last_rc, last_out = 1, ""
    for via, dest, remote_cmd, kw in attempts:
        rc, out = _ssh(dest, remote_cmd, timeout=timeout, **kw)
        if rc == 0 and out:
            return rc, out, via
        last_rc, last_out = rc, out
    return last_rc, last_out, None


def _parse_iso(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def check(stale_sec: float = 600.0) -> dict:
    now = time.time()
    out: dict = {"checked_at": datetime.now(timezone.utc).isoformat(),
                 "i9_host": I9_HOST, "ok": False}

    # 1) i9 转发端（LAN 不通时回退 tailnet）
    rc, text, i9_dest = _ssh_i9(I9_CMD)
    out["i9_target"] = i9_dest
    out["i9_reachable"] = (rc == 0 and bool(text))
    out["forwarder_active"] = out["forwarder_enabled"] = None
    if out["i9_reachable"]:
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        out["forwarder_active"] = lines[0] if len(lines) > 0 else None
        out["forwarder_enabled"] = lines[1] if len(lines) > 1 else None

    # 2) LXC 接收端 + 落盘新鲜度（PVE 不通时回退 LXC tailnet 直连 / 经 mac-03 代理）
    rc2, text2, lxc_via = _ssh_lxc(LXC_CMD_ON_LXC, timeout=30)
    out["lxc_via"] = lxc_via
    # pct exec 里 python 自带多行输出；取最后一行 JSON
    parsed = None
    for line in reversed((text2 or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                parsed = json.loads(line)
                break
            except Exception:
                continue
    if parsed is None:
        out["lxc_reachable"] = False
        out["receiver_active"] = out["receiver_enabled"] = None
        out["rows"] = 0
        out["last_received_at"] = None
        out["freshness_s"] = None
    else:
        out["lxc_reachable"] = (rc2 == 0)
        out["receiver_active"] = parsed.get("receiver_active")
        out["receiver_enabled"] = parsed.get("receiver_enabled")
        out["rows"] = parsed.get("rows", 0)
        out["last_received_at"] = parsed.get("last_ts")
        ts = _parse_iso(parsed.get("last_ts"))
        out["freshness_s"] = round(now - ts, 1) if ts else None

    active_ok = (out.get("forwarder_active") == "active" and out.get("forwarder_enabled") == "enabled")
    recv_ok = (out.get("receiver_active") == "active" and out.get("receiver_enabled") == "enabled")
    fresh = (isinstance(out.get("freshness_s"), (int, float)) and -60 <= out["freshness_s"] <= stale_sec)
    if not out.get("i9_reachable"):
        out["verdict"] = "i9-unreachable"
    elif active_ok and recv_ok and fresh:
        out["verdict"] = "ok"
        out["ok"] = True
    else:
        out["verdict"] = "degraded"
    out["checks"] = {"forwarder_ok": bool(active_ok), "receiver_ok": bool(recv_ok), "fresh": bool(fresh),
                     "stale_sec": stale_sec}
    return out


def repair(res: dict) -> list[str]:
    """只在对应服务非 active 时重启一次，返回动作列表（供自愈与审计）。"""
    actions: list[str] = []
    if res.get("i9_reachable") and res.get("forwarder_active") != "active":
        dest = res.get("i9_target") or f"root@{I9_HOST}"
        rc, _ = _ssh(dest, "systemctl restart i9-journal-forwarder.service")
        actions.append(f"restart i9-journal-forwarder.service ({dest}) rc={rc}")
    if res.get("lxc_reachable") and res.get("receiver_active") != "active":
        via = res.get("lxc_via")
        if via == "lxc-tailnet-direct":
            rc, _ = _ssh(f"root@{LXC_FALLBACK_HOST}",
                         "systemctl restart i9-forensics-receiver.service", key=LXC_KEY)
        elif via == "pve-via-mac03":
            rc, _ = _ssh(f"root@{PVE_HOST}",
                         "pct exec 100 -- systemctl restart i9-forensics-receiver.service",
                         extra_opts=MAC03_PROXY_OPTS)
        else:
            rc, _ = _ssh(f"root@{PVE_HOST}",
                         "pct exec 100 -- systemctl restart i9-forensics-receiver.service")
        actions.append(f"restart i9-forensics-receiver.service rc={rc}")
    return actions


def main() -> int:
    ap = argparse.ArgumentParser(description="i9 journal 取证链健康检查")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--stale-sec", type=float, default=600.0)
    ap.add_argument("--repair", action="store_true",
                    help="服务非 active 时重启一次并重查（仅动作一次，不循环重启）")
    args = ap.parse_args()
    res = check(args.stale_sec)
    if args.repair and not res.get("ok"):
        res["repair"] = repair(res)
        if res["repair"]:
            time.sleep(2.0)
            recheck = check(args.stale_sec)
            recheck["repair"] = res["repair"]
            res = recheck
    if args.json:
        print(json.dumps(res, ensure_ascii=False))
    else:
        def c(v):
            return {"active": "✔", "enabled": "✔", "inactive": "✘", "disabled": "✘"}.get(str(v), str(v))
        print("=== i9 取证链健康 ===")
        print(f"  i9 可达      : {res.get('i9_reachable')}")
        print(f"  转发端服务   : {res.get('forwarder_active')} / {res.get('forwarder_enabled')} {c(res.get('forwarder_active'))}")
        print(f"  接收端服务   : {res.get('receiver_active')} / {res.get('receiver_enabled')} {c(res.get('receiver_active'))}")
        print(f"  落盘条数     : {res.get('rows')}")
        print(f"  最后入库     : {res.get('last_received_at')}（距今 {res.get('freshness_s')} 秒）")
        print(f"  结论         : {res.get('verdict')}")
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
