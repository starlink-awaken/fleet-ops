#!/usr/bin/env python3
"""决策依赖证据工具 —— L4「真实用户使用」要素的唯一不可伪造口径。

## 为什么需要它

`/v1/usage` 的访问次数**不能**证明"真实用户使用"：那里面有自动化探测、
有开发者自测。把打开次数当使用量，就是伪造证据。

**唯一不可伪造的口径是「决策依赖」**：有人看到某条告警 → 判断 → 采取动作 → 有结果。
本工具做两件事：
  1. **列候选**：从告警生命周期里自动找出"可能是人处理的"事件
  2. **收确认**：由当事人确认并署名 —— **署名这个动作本身就是证据**

## 候选是怎么算出来的（保守）

一条告警算候选，当且仅当：
  - 曾经 firing，且现在是 resolved
  - resolved 时刻前后 N 小时内，有 `service-ctl-audit.jsonl` 的操作记录
    （说明有人主动动过服务，而不是它自己好了）

**明确排除**：看门狗自动拉起的服务。那是机器自愈，不是"人依据告警做了决定"。
排除方式：看 `service-ctl-audit.jsonl` —— 它只记录 service_ctl 的**人工**操作，
看门狗不走这个通道。所以有审计记录 ⇒ 大概率是人。但仍需人确认。

## 用法

    python3 tools/decision_dependency.py --candidates     # 列候选（默认）
    python3 tools/decision_dependency.py --confirm <id> --by <署名> --note "做了什么"
    python3 tools/decision_dependency.py --list           # 看已确认的

证据落盘：<genesis>/genesis-collaboration/evidence/decision-dependency/*.json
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

try:
    import tomllib
except ModuleNotFoundError:
    tomllib = None  # type: ignore

STATE = Path.home() / ".local/state/fleet-ops"
ALERTS = STATE / "alerts.json"
CTL_AUDIT = STATE / "service-ctl-audit.jsonl"
GENESIS = Path(
    os.environ.get("GENESIS_ROOT")
    or (Path.home() / "Documents" / "@WorldGenesis" / "world-genesis-v1.0")
)
OUT_DIR = GENESIS / "genesis-collaboration" / "evidence" / "decision-dependency"
WINDOW_HOURS = 6


def load_jsonl(p: Path) -> list[dict]:
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except Exception:
            continue
    return out


def load_alerts() -> dict:
    if not ALERTS.exists():
        return {}
    try:
        return json.loads(ALERTS.read_text(encoding="utf-8"))
    except Exception:
        return {}


def candidates() -> list[dict]:
    """告警 resolved 且窗口内有 service_ctl 人工操作 ⇒ 候选。"""
    alerts = load_alerts()
    audit = load_jsonl(CTL_AUDIT)
    out = []
    for key, ev in alerts.items():
        if not isinstance(ev, dict):
            continue
        if ev.get("status") != "resolved":
            continue
        resolved_ts = ev.get("resolved_ts")
        if not resolved_ts:
            continue
        lo, hi = resolved_ts - WINDOW_HOURS * 3600, resolved_ts + WINDOW_HOURS * 3600
        hits = [a for a in audit if lo <= float(a.get("ts") or 0) <= hi]
        # 扩展来源：除 service_ctl 外，jobs.jsonl 里带 --write/--apply 的运维动作也算。
        # 理由（2026-12-12 实测缺口）：修 generated drift 走的是 inventory_gen --write，
        # 不走 service_ctl ⇒ 旧的单一来源会漏掉真实处置。但**仍要求动作与告警相关**，
        # 且**必须人工确认**——自动只负责"列候选"，不负责"断言因果"。
        if not hits:
            jobs = load_jsonl(STATE / "jobs.jsonl")
            hits = [{"ts": j.get("ts"), "action": (j.get("job") or "") + ":" + (j.get("status") or ""),
                     "name": j.get("job"), "from": "jobs.jsonl"}
                    for j in jobs
                    if lo <= float(j.get("ts") or 0) <= hi
                    and any(k in json.dumps(j, ensure_ascii=False) for k in ("--write", "--apply", "restart"))]
        # 第三来源：手工动作日志（log-action.py 写入）。
        # 这是**最直接**的证据：有人明确记录"我因为这条告警做了什么"。
        # 要求：必须有 by（署名）+ alert 字段匹配本条告警。
        if not hits:
            manual = load_jsonl(STATE / "manual-actions.jsonl")
            hits = [{"ts": m.get("ts"), "action": m.get("action"), "name": m.get("target"),
                     "by": m.get("by"), "from": "manual-actions"}
                    for m in manual
                    if m.get("by") and m.get("alert") == key
                    and lo <= float(m.get("ts") or 0) <= hi]
        if not hits:
            continue
        # ★ 因果性收紧（2026-12-12 实测踩到假阳性）：
        # 只按"时间窗内有任意人工动作"会把不相干的操作算进来
        # （实测 infer-01/cpu 的"人工动作"是 6 小时前 restart omlx）。
        # 至少要求**动作对象与该告警涉及的主机/服务相关**。
        host = key.split("/")[0]
        def _related(a: dict) -> bool:
            blob = " ".join(str(a.get(k) or "") for k in ("name", "service", "host", "target"))
            return host in blob or blob.strip() == ""
        related = [a for a in hits if _related(a)]
        if not related:
            continue
        hits = related
        out.append({
            "id": key.replace("/", "__"),
            "alert_key": key,
            "severity": ev.get("severity"),
            "msg": ev.get("msg"),
            "resolved_at": datetime.fromtimestamp(resolved_ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "firing_count": ev.get("count"),
            "ctl_actions": [
                {"ts": datetime.fromtimestamp(float(a.get("ts") or 0), timezone.utc)
                 .strftime("%Y-%m-%dT%H:%M:%SZ"),
                 "action": a.get("action"),
                   "service": a.get("name") or a.get("service"),
                   # 来源可辨识：service-ctl / jobs / manual-actions。
                   # 复核方需要知道"这条证据是怎么来的"，不能混为一谈。
                   "from": a.get("from") or "service-ctl",
                   "by": a.get("by")}
                for a in hits
            ],
        })
    return sorted(out, key=lambda x: x["resolved_at"], reverse=True)


def confirm(cid: str, by: str, note: str) -> int:
    cands = candidates()
    hit = next((c for c in cands if c["id"] == cid), None)
    if hit is None:
        print(f"[FAIL] 候选 {cid} 不存在（可能已被确认，或告警又变了）", file=sys.stderr)
        print("       先跑 --candidates 看当前候选", file=sys.stderr)
        return 2
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    rec = {
        "confirmed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "confirmed_by": by,
        "note": note,
        "candidate": hit,
        "significance": (
            "本条证明「有人依据运维中枢的告警做过决定」——"
            "这是 L4「真实用户使用」要素不可伪造的证据形式。"
            "确认人署名即承担该陈述的真实性。"
        ),
    }
    path = OUT_DIR / f"{hit['resolved_at'].replace(':','').replace('-','')}-{cid}.json"
    path.write_text(json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[OK] 已记录：{path}")
    print(f"     确认人={by}  告警={hit['alert_key']}  人工动作={len(hit['ctl_actions'])} 次")
    return 0


def list_confirmed() -> int:
    if not OUT_DIR.exists():
        print("  还没有已确认的决策依赖证据。")
        return 0
    files = sorted(OUT_DIR.glob("*.json"))
    print(f"  已确认 {len(files)} 条：")
    for f in files:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        c = d.get("candidate") or {}
        print("   %s  %-34s by=%s" % (
            d.get("confirmed_at", "?")[:19], c.get("alert_key", "?"), d.get("confirmed_by", "?")))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="决策依赖证据工具")
    ap.add_argument("--candidates", action="store_true", help="列出候选（默认）")
    ap.add_argument("--confirm", metavar="ID", help="确认某候选并署名")
    ap.add_argument("--by", help="确认人署名（--confirm 必填）")
    ap.add_argument("--note", default="", help="做了什么处置")
    ap.add_argument("--list", action="store_true", help="看已确认的")
    args = ap.parse_args()

    if args.list:
        return list_confirmed()
    if args.confirm:
        if not args.by:
            print("[FAIL] --confirm 需要 --by <署名>", file=sys.stderr)
            print("       署名即承担该陈述的真实性，不可代签。", file=sys.stderr)
            return 2
        return confirm(args.confirm, args.by, args.note)

    cands = candidates()
    print(f"=== 决策依赖候选（告警 resolved + 窗口内有人工动作，近 {WINDOW_HOURS}h）===")
    if not cands:
        print("  无候选。")
        print("  说明：候选要求『告警已 resolved』且『同期有**相关**人工动作』。")
        print("        ⚠ 关键区分（2026-12-12 实测）：『动作导致告警消失』**不等于**")
        print("          『看到告警后去处置』。例：修好 generated 漂移后 cycle 自动 resolve，")
        print("          这属于前者 —— 不算决策依赖。真正算的是：先看到告警，再去动作。")
        print("        看门狗自动拉起不算（那是机器自愈，不是人依据告警做了决定）。")
        return 0
    for c in cands:
        print("  %s" % c["id"])
        print("    告警: %-34s [%s] 触发 %s 次" % (
            c["alert_key"], c["severity"], c["firing_count"]))
        print("    解除: %s" % c["resolved_at"])
        for a in c["ctl_actions"][:3]:
            print("    人工动作: %s %s %s" % (a["ts"], a["action"], a["service"]))
        print()
    print("  确认（署名）: python3 tools/decision_dependency.py --confirm <ID> --by <你的名字> --note \"...\"")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
