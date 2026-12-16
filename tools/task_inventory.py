#!/usr/bin/env python3
"""任务对账：预期任务（cron/LaunchAgent）× 实际执行（jobs.jsonl）。

## 解决什么问题

用户原话：「不知道具体哪个任务挂了或者不可用，但是不感知。」

服务层解决"端口在不在"；**任务层解决"作业有没有在跑、跑成没成"**。
两者是不同的失败模式：服务挂了端口消失，任务挂了会**静默地什么都不发生**。

## 判定口径

对每个「预期任务」（来自 crontab / LaunchAgent / cycle.sh 的 step 清单）：

| 状态 | 判据 | 含义 |
|---|---|---|
| `STALLED` | 最近一次执行距今 > 2× 预期周期 | **最危险**：cron 被删/进程卡死，完全静默 |
| `FAILING` | 近 N 次失败率 > 阈值（默认 20%） | 在跑但一直失败 |
| `OK` | 有执行且失败率低 | 正常 |
| `UNDECLARED` | jobs.jsonl 里有、预期清单里没有 | 未登记的作业 |

## 数据源

- 实际：`~/.local/state/fleet-ops/jobs.jsonl`（`cycle.sh` 的 step 函数写入）
- 预期：`crontab -l` + `~/Library/LaunchAgents/*.plist` + 内置的 cycle step 清单

## 用法

    python3 tools/task_inventory.py             # 人类可读
    python3 tools/task_inventory.py --json
    python3 tools/task_inventory.py --write     # 落盘供观察台
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

STATE = Path.home() / ".local" / "state" / "fleet-ops"
JOBS = STATE / "jobs.jsonl"

# cycle.sh 内的 step 清单 = "预期任务" + **各自的周期**。
# ⚠ 周期必须分开写：drift_check / v6_exposure 等是每小时一次，用 300s 阈值判停滞
#   会全被误报 STALLED（2026-12-11 实测：5 个作业被误判）。
CYCLE_STEPS: dict[str, int] = {
    # 每个 cycle（300s）
    "alert_recover": 300, "collect": 300, "serve_guard": 300,
    "heartbeat": 300, "derp_tls": 300, "derp_map": 300,
    "snapshot_push": 300, "service_health": 300, "service_incidents": 300,
    "unit_endpoint_health": 300,
    # 每小时（cycle.sh 里有 marker 控制）
    "v6_exposure": 3600, "drift_check": 3600, "schedule_check": 3600,
    "events_pull": 3600, "maintenance_check": 3600,
}
DEFAULT_PERIOD_S = 300

FAIL_RATE_THRESHOLD = 0.2
RECENT_WINDOW_S = 7200   # 失败率只看最近 2 小时（否则历史故障会长期拉高，误判为"现在还在挂"）
MAX_ITEMS = 200


def load_jobs() -> list[dict]:
    if not JOBS.exists():
        return []
    out = []
    for line in JOBS.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def norm_ts(r: dict) -> float | None:
    for k in ("ts", "time", "at", "timestamp"):
        v = r.get(k)
        if isinstance(v, (int, float)):
            return float(v)
        if isinstance(v, str):
            try:
                return float(v)
            except ValueError:
                pass
    return None


def crontab_tasks() -> list[dict]:
    try:
        out = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return []
    tasks = []
    for line in out.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        tasks.append({"id": f"cron:{line[:48]}", "driver": "cron", "raw": line})
    return tasks


def launchagent_tasks() -> list[dict]:
    d = Path.home() / "Library" / "LaunchAgents"
    if not d.exists():
        return []
    tasks = []
    for p in sorted(d.glob("*.plist")):
        if "disabled-by-cron" in p.name:
            continue  # 已被 cron 取代，不算预期
        tasks.append({"id": f"launchd:{p.stem}", "driver": "launchd", "raw": p.name})
    return tasks


def analyze(jobs: list[dict], now: float) -> dict:
    by_job: dict[str, list[dict]] = {}
    for j in jobs:
        name = j.get("job") or "?"
        by_job.setdefault(name, []).append(j)

    rows = []
    for name, items in sorted(by_job.items()):
        items = sorted(items, key=lambda r: norm_ts(r) or 0)
        # 失败率只看**时间窗口内**的记录：历史故障不应长期污染"现在是否健康"
        in_window = [r for r in items
                     if (norm_ts(r) or 0) >= now - RECENT_WINDOW_S]
        sample = in_window[-MAX_ITEMS:] if in_window else []
        fails = sum(1 for r in sample if r.get("status") != "ok")
        last_ts = norm_ts(items[-1]) if items else None
        age = (now - last_ts) if last_ts else None
        rate = (fails / len(sample)) if sample else 0.0

        # 按**该任务自己的周期**判停滞：每小时任务的阈值不能按 300s 算。
        period = CYCLE_STEPS.get(name, DEFAULT_PERIOD_S)
        if age is not None and name in CYCLE_STEPS and age > 2.5 * period:
            status = "STALLED"
        elif not sample:
            status = "IDLE"  # 窗口内无执行（低频或偶发任务）
        else:
            last_failed = items[-1].get("status") != "ok"
            if last_failed:
                # 最后一次就失败 => 现在就是坏的，最可操作
                status = "FAILING"
            elif rate > FAIL_RATE_THRESHOLD:
                # 最后一次成功但近期频繁失败 => 抖动，需关注但不等于现在挂
                status = "DEGRADED"
            else:
                status = "OK"

        rows.append({
            "job": name,
            "runs": len(sample),
            "fails": fails,
            "fail_rate": round(rate, 3),
            "last_status": items[-1].get("status") if items else None,
            "last_age_s": round(age) if age is not None else None,
            "status": status,
        })
    return {"rows": rows}


def main() -> int:
    ap = argparse.ArgumentParser(description="任务对账")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()

    now = time.time()
    jobs = load_jobs()
    res = analyze(jobs, now)

    # 预期清单 vs 实际
    seen = {r["job"] for r in res["rows"]}
    declared = set(CYCLE_STEPS) | {t["id"].split(":", 1)[1] for t in crontab_tasks()}
    missing_expected = sorted(s for s in CYCLE_STEPS if s not in seen)
    for name in missing_expected:
        res["rows"].append({"job": name, "runs": 0, "fails": 0, "fail_rate": 0.0,
                            "last_age_s": None, "status": "STALLED",
                            "note": "预期在 cycle.sh 内但 jobs.jsonl 无记录"})

    undeclared = sorted(seen - set(CYCLE_STEPS))

    counts: dict[str, int] = {}
    for r in res["rows"]:
        counts[r["status"]] = counts.get(r["status"], 0) + 1

    out = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        "jobs_total": len(res["rows"]),
        "counts": counts,
        "stalled": [r for r in res["rows"] if r["status"] == "STALLED"],
        "failing": [r for r in res["rows"] if r["status"] == "FAILING"],
        "degraded": [r for r in res["rows"] if r["status"] == "DEGRADED"],
        "rows": res["rows"],
        "undeclared": undeclared,
        "launchagents": len(launchagent_tasks()),
        "cron_lines": len(crontab_tasks()),
    }

    if args.write:
        STATE.mkdir(parents=True, exist_ok=True)
        (STATE / "task-inventory.json").write_text(
            json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        out["written_to"] = str(STATE / "task-inventory.json")

    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    print(f"=== 任务对账（{out['jobs_total']} 个作业）===")
    print(f"  {out['counts']}")
    print(f"  cron 行 {out['cron_lines']} / LaunchAgent {out['launchagents']}")
    if out["stalled"]:
        print(f"\n  🛑 STALLED（预期在跑但没动静）{len(out['stalled'])}：")
        for r in out["stalled"]:
            print(f"    {r['job']:24s} runs={r['runs']} note={r.get('note','')}")
    if out["failing"]:
        print(f"\n  ⚠ FAILING（最后一次就失败 = 现在是坏的）{len(out['failing'])}：")
        for r in out["failing"]:
            print(f"    {r['job']:24s} last={r.get('last_status')} 近期 {r['fails']}/{r['runs']}")
    if out.get("degraded"):
        print(f"\n  ~ DEGRADED（最后成功但近期抖动）{len(out['degraded'])}：")
        for r in out["degraded"]:
            print(f"    {r['job']:24s} {r['fails']}/{r['runs']} = {r['fail_rate']*100:.0f}% 失败")
    if out["undeclared"]:
        print(f"\n  🆕 UNDECLARED（在跑但不在预期清单）{len(out['undeclared'])}：{out['undeclared']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
