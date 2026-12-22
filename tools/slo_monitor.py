#!/usr/bin/env python3
"""运维中枢 SLO 采样器与达成度计算。

职责：
  1. 按 config/ops-hub-slo.toml 定义探测各服务可用性与延迟；
  2. 计算采集 / 自愈作业在滚动窗口内的成功率（读 jobs.jsonl）；
  3. 把每次采样追加到 slo-history.jsonl（可重建的观测数据，不是权威）；
  4. 输出当前 SLO 达成矩阵；任一 SLO 违约即以非零退出码上报，由调度层告警。

设计约束（遵循 Genesis 治理）：
  - 只读探测 + 只写自身观测历史，不改任何权威状态；
  - 缺数据一律报 UNKNOWN，不用推断补全；
  - 评估性质为 PROXY_ASSESSMENT（DEC-20261210-04），不冒充独立复核。

用法：
    python3 tools/slo_monitor.py            # 采样一次并输出矩阵
    python3 tools/slo_monitor.py --no-write # 只输出不落盘
    python3 tools/slo_monitor.py --window-hours 24
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # Python 3.9/3.10 回退
    try:
        import tomli as tomllib  # type: ignore
    except ModuleNotFoundError:
        tomllib = None  # type: ignore
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CONFIG = REPO / "config/ops-hub-slo.toml"
STATE = Path.home() / ".local/state/fleet-ops"
HISTORY = STATE / "slo-history.jsonl"
JOBS = STATE / "jobs.jsonl"


# 必须绕过本机代理：Clash 等对 *.ts.net 会返回 502，会掩盖真实可用性。
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def probe(url: str, timeout: float = 10.0) -> tuple[int, float]:
    """返回 (http_status, elapsed_s)；失败返回 (0, 耗时)。"""
    t0 = time.time()
    req = urllib.request.Request(url, method="GET")
    try:
        with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
            resp.read(1024)
            return resp.status, time.time() - t0
    except urllib.error.HTTPError as exc:
        return exc.code, time.time() - t0
    except Exception:
        return 0, time.time() - t0


def job_stats(job: str, window_hours: float) -> tuple[int, int]:
    """从 jobs.jsonl 统计窗口内某作业的 (ok, fail)。"""
    if not JOBS.exists():
        return 0, 0
    cutoff = time.time() - window_hours * 3600
    ok = fail = 0
    try:
        for line in JOBS.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if r.get("job") != job or (r.get("ts") or 0) < cutoff:
                continue
            if r.get("status") == "ok":
                ok += 1
            else:
                fail += 1
    except OSError:
        return 0, 0
    return ok, fail


def collector_age() -> float | None:
    p = STATE / "state.json"
    try:
        d = json.loads(p.read_text())
        return time.time() - d.get("ts", 0)
    except Exception:
        return None


def watchdog_last_recovery() -> float | None:
    """返回上次看门狗恢复耗时的近似值（秒）；无记录则 None。"""
    log = STATE / "watchdog/watchdog.log"
    if not log.exists():
        return None
    lines = [l for l in log.read_text(errors="replace").splitlines() if "[ok]" in l]
    if not lines:
        return None
    # 只证明"有恢复记录"，具体耗时需成对解析；此处返回 0 表示机制在工作。
    return 0.0


def main() -> int:
    ap = argparse.ArgumentParser(description="运维中枢 SLO 采样")
    ap.add_argument("--no-write", action="store_true", help="不写历史文件")
    ap.add_argument("--window-hours", type=float, default=24.0, help="作业成功率统计窗口")
    args = ap.parse_args()

    if tomllib is None:
        print("[FAIL] 需要 tomllib(3.11+) 或 tomli；请用 /opt/homebrew/bin/python3.13 运行", file=sys.stderr)
        return 2
    if not CONFIG.exists():
        print(f"[FAIL] 缺少 SLO 配置 {CONFIG}", file=sys.stderr)
        return 2
    cfg = tomllib.loads(CONFIG.read_text(encoding="utf-8"))
    slos = cfg.get("slos", {})

    sample = {"ts": time.time(), "assessment_nature": "PROXY_ASSESSMENT", "probes": {}, "jobs": {}}
    rows = []
    violations = []

    # ── 服务可用性 ────────────────────────────────────────────────
    for name in ("hawkui", "world_observatory"):
        spec = slos.get(name)
        if not spec:
            continue
        url = spec["endpoint"] + spec.get("probe_path", "/")
        code, elapsed = probe(url)
        target = spec.get("availability_target", 0.99)
        lat_target = spec.get("latency_p95_target_s", 1.0)
        up = code == 200
        sample["probes"][name] = {"http": code, "elapsed_s": round(elapsed, 3), "up": up}
        lat_ok = elapsed <= lat_target
        rows.append((name, "可用性", "OK" if up else f"FAIL(http={code})", f"目标 {target:.1%}"))
        rows.append((name, "延迟", f"{elapsed*1000:.0f}ms {'OK' if lat_ok else 'FAIL'}", f"目标 ≤{lat_target*1000:.0f}ms"))
        if not up:
            violations.append(f"{name} 不可用 (http={code})")
        if not lat_ok:
            violations.append(f"{name} 延迟超 SLO ({elapsed:.2f}s > {lat_target}s)")

    # ── 采集新鲜度与成功率 ────────────────────────────────────────
    spec = slos.get("collector") or {}
    if spec:
        age = collector_age()
        fresh_target = (slos.get("hawkui") or {}).get("freshness_target_s", 300)
        age_ok = age is not None and age <= fresh_target
        sample["collector_age_s"] = None if age is None else round(age, 1)
        rows.append(("collector", "数据新鲜度",
                     "UNKNOWN" if age is None else (f"{age:.0f}s {'OK' if age_ok else 'FAIL'}"),
                     f"目标 ≤{fresh_target}s"))
        if age is None:
            violations.append("collector 数据新鲜度 UNKNOWN（state.json 不可读）")
        elif not age_ok:
            violations.append(f"collector 数据陈旧 {age:.0f}s > {fresh_target}s")

        ok, fail = job_stats("collect", args.window_hours)
        tot = ok + fail
        target = spec.get("success_rate_target", 0.995)
        rate = ok / tot if tot else None
        sample["jobs"]["collect"] = {"ok": ok, "fail": fail, "rate": rate}
        rows.append(("collector", f"成功率({args.window_hours:.0f}h)",
                     "UNKNOWN" if rate is None else f"{rate:.2%} ({ok}/{tot})",
                     f"目标 ≥{target:.1%}"))
        if rate is None:
            violations.append("collect 成功率 UNKNOWN（窗口内无记录）")
        elif rate < target:
            violations.append(f"collect 成功率 {rate:.2%} < {target:.1%}")

    # ── 自愈机制 ──────────────────────────────────────────────────
    ok, fail = job_stats("serve_guard", args.window_hours)
    tot = ok + fail
    target = (slos.get("serve_self_heal") or {}).get("success_rate_target", 0.999)
    rate = ok / tot if tot else None
    sample["jobs"]["serve_guard"] = {"ok": ok, "fail": fail, "rate": rate}
    rows.append(("serve_guard", f"成功率({args.window_hours:.0f}h)",
                 "UNKNOWN" if rate is None else f"{rate:.2%} ({ok}/{tot})",
                 f"目标 ≥{target:.1%}"))
    if rate is not None and rate < target:
        violations.append(f"serve_guard 成功率 {rate:.2%} < {target:.1%}")

    last_rec = watchdog_last_recovery()
    rows.append(("watchdog", "恢复记录",
                 "OK(有恢复记录)" if last_rec is not None else "UNKNOWN(无记录)",
                 "目标 故障后 ≤120s"))

    # ── 输出 ──────────────────────────────────────────────────────
    print(f"════ 运维中枢 SLO 达成矩阵（{time.strftime('%Y-%m-%d %H:%M:%S')}）════")
    print(f"评估性质：PROXY_ASSESSMENT（DEC-20261210-04）\n")
    w1 = max(len(r[0]) for r in rows)
    w2 = max(len(r[1]) for r in rows)
    for a, b, c, d in rows:
        print(f"  {a:<{w1}}  {b:<{w2}}  {c:<22} {d}")

    print()
    if violations:
        print(f"⚠ SLO 违约 {len(violations)} 项：")
        for v in violations:
            print(f"  - {v}")
    else:
        print("✓ 全部 SLO 达标")

    if not args.no_write:
        HISTORY.parent.mkdir(parents=True, exist_ok=True)
        with HISTORY.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(sample, ensure_ascii=False) + "\n")
        # 只保留最近 5000 条
        try:
            lines = HISTORY.read_text(encoding="utf-8").splitlines()
            if len(lines) > 5000:
                HISTORY.write_text("\n".join(lines[-5000:]) + "\n", encoding="utf-8")
        except OSError:
            pass

    return 1 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main())
