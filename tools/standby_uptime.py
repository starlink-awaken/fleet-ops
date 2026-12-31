#!/usr/bin/env python3
"""备用中枢长期可用性监测 —— F4 恢复责任的过渡证据。

## 为什么需要它

F4 完整接管演练要停主中枢，而 T01 三十日观察窗（12-12→01-11）正在跑，
停中枢会中断观察窗数据 ⇒ 现在不能做。

但"备用机到底能不能长期稳定出数"这个问题，**不需要停机也能回答**：
让备用机持续采集，累积 N 天的成功率。若它连续多日都能独立采到大部分节点，
那"接管时能出数"的前提就有了实测支撑。

## 它做什么

每次运行：
  1. 在备用机上跑一次全量 service_inventory（用 standby key）
  2. 记录：节点覆盖、服务数、耗时、失败原因分布
  3. 追加到 history.jsonl

## 它不做什么（边界）

**这不是接管演练。** 它不验证：
  - 主中枢停机时备用机能否接管入口
  - 看门狗是否切换
  - 告警链路是否随之中断

所以它产出的证据**只能**支撑"备用机数据面长期可用"，
**不能**用来宣称"恢复责任成立"。

## 用法

    python3 tools/standby_uptime.py --run        # 采一次并记录
    python3 tools/standby_uptime.py --status     # 看累积成功率
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

STATE = Path.home() / ".local/state/fleet-ops"
HIST = STATE / "standby-uptime.jsonl"
STANDBY = "xiamingxing@100.106.3.109"
PY = "/opt/homebrew/bin/python3"
KEY = "$HOME/.ssh/id_ed25519_standby"


def sh(cmd: list[str] | str, timeout: int = 600) -> subprocess.CompletedProcess:
    if isinstance(cmd, str):
        return subprocess.run(cmd, shell=True, capture_output=True, text=True,
                              timeout=timeout, errors="replace")
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                          errors="replace")


REPO = Path(__file__).resolve().parent.parent
TRACKED_REMOTE_FILES = [
    "tools/service_inventory.py",
    "tools/discover_services.py",
    "inventory/hosts.toml",
    "config/tailscale-service-registry.toml",
]


def _probe_remote_shas() -> dict[str, str] | None:
    files = " ".join(TRACKED_REMOTE_FILES)
    p = sh([
        "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", STANDBY,
        f"cd ~/Project/fleet-ops && /usr/bin/shasum -a 256 {files}",
    ], timeout=25)
    if p.returncode != 0:
        return None
    out = {}
    for line in (p.stdout or "").splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and len(parts[0]) == 64:
            out[parts[1].strip()] = parts[0]
    return out if out else None


def _compute_script_drift(remote_shas: dict[str, str] | None) -> list[str] | None:
    """返回与中枢本地文件 SHA-256 不一致的路径；远端探测失败返回 None（UNKNOWN）。"""
    if remote_shas is None:
        return None
    drift = []
    for rel in TRACKED_REMOTE_FILES:
        lp = REPO / rel
        if not lp.is_file():
            continue
        local_sha = hashlib.sha256(lp.read_bytes()).hexdigest()
        if remote_shas.get(rel) != local_sha:
            drift.append(rel)
    return drift


def run_once() -> dict:
    remote_shas = _probe_remote_shas()
    t0 = time.time()
    p = sh([
        "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", STANDBY,
        f'cd ~/Project/fleet-ops && FLEET_SSH_IDENTITY={KEY} '
        f'timeout 500 {PY} tools/service_inventory.py --json 2>/dev/null',
    ], timeout=600)
    elapsed = round(time.time() - t0, 1)
    raw = (p.stdout or "").strip()
    rec = {
        "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "day": datetime.now().strftime("%Y-%m-%d"),
        "elapsed_s": elapsed,
        "script_drift": _compute_script_drift(remote_shas),
        "ok": False,
    }
    if not raw.startswith("{"):
        rec["error"] = (p.stderr or raw or "no output")[:200]
        return rec
    try:
        d = json.loads(raw)
    except Exception as exc:
        rec["error"] = f"invalid json: {exc}"
        return rec
    rec.update({
        "ok": True,
        "nodes_scanned": d.get("nodes_scanned"),
        "nodes_total": d.get("nodes_total"),
        "service_rows": len(d.get("rows") or []),
        "counts": d.get("counts"),
        "scan_errors": len(d.get("scan_errors") or []),
        "error_nodes": [e.get("node") for e in (d.get("scan_errors") or [])][:10],
    })
    return rec


def append(rec: dict) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    with HIST.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def load() -> list[dict]:
    if not HIST.exists():
        return []
    out = []
    for line in HIST.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except Exception:
            continue
    return out


def status() -> int:
    rows = load()
    if not rows:
        print("  还没有记录。先跑 --run。")
        return 0
    print(f"=== 备用机采集可用性（共 {len(rows)} 次采样）===")
    days = sorted({r["day"] for r in rows})
    ok_rows = [r for r in rows if r.get("ok")]
    print(f"  采样天数: {len(days)}（{days[0]} ~ {days[-1]}）")
    print(f"  成功采样: {len(ok_rows)}/{len(rows)}"
          f"（{100.0*len(ok_rows)/len(rows):.1f}%）")
    if ok_rows:
        cov = [r.get("nodes_scanned") or 0 for r in ok_rows]
        tot = [r.get("nodes_total") or 0 for r in ok_rows]
        print(f"  节点覆盖: 最小 {min(cov)} / 最大 {max(cov)} / 中位 {sorted(cov)[len(cov)//2]}"
              f"（总数 {tot[-1]}）")
        el = [r.get("elapsed_s") or 0 for r in ok_rows]
        print(f"  采集耗时: 最小 {min(el)}s / 最大 {max(el)}s")
    print()
    print("  ⚠ 边界：这**不是**接管演练。只支撑『备用机数据面长期可用』，")
    print("     不能用来宣称『恢复责任成立』（那需 F4 完整演练）。")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="备用中枢长期可用性监测")
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--status", action="store_true")
    args = ap.parse_args()
    if args.status:
        return status()
    if not args.run:
        ap.print_help()
        return 0
    print("=== 采样备用机采集能力 ===")
    rec = run_once()
    append(rec)
    if rec["ok"]:
        print(f"  OK  {rec['day']}  节点 {rec['nodes_scanned']}/{rec['nodes_total']}"
              f"  服务 {rec['service_rows']} 项  耗时 {rec['elapsed_s']}s")
        if rec.get("error_nodes"):
            print(f"  未采到: {', '.join(rec['error_nodes'])}")
        drift = rec.get("script_drift")
        if drift:
            print(f"  ⚠ 备用机脚本/清单与中枢不一致 {len(drift)} 项: {', '.join(drift)}")
        elif drift is None:
            print("  脚本/清单漂移探测失败（UNKNOWN）")
    else:
        print(f"  FAIL  {rec['day']}  {rec.get('error','')[:120]}")
    print(f"  已追加到 {HIST}")
    return 0 if rec["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
