#!/usr/bin/env python3
"""记录一次人工运维动作 —— 让「告警 → 处置」的因果可被审计。

## 为什么需要它

L4 的「真实用户使用」要素不能用访问次数证明（那含自动化探测）。
唯一不可伪造的口径是**决策依赖**：有人看到告警 → 判断 → 动作 → 结果。

但现有的自动证据源有两个盲区：
  1. `service-ctl-audit.jsonl` 只记 `service_ctl` 的操作
  2. `jobs.jsonl` 只记定时作业

**手工动作**（`kill` 失控进程、改配置、重启服务…）没有任何地方记录。
本工具补上这个盲区 —— 但**要求署名**，因为未署名的记录无法证明"有人做过"。

## 用法

    # 记录一次动作（必须署名）
    python3 tools/log-action.py --by 创造者 \
        --target infer-01 --action "kill 失控 grep" \
        --note "看到 cpu 96% 告警，查到一个 grep 跑了 40 小时占 5.5GB"

    # 关联到某条告警（可选，但强烈建议 —— 这是因果链的关键）
    python3 tools/log-action.py --by 创造者 \
        --target infer-01 --action "kill 失控 grep" \
        --alert infer-01/cpu --note "..."

    # 看最近记录
    python3 tools/log-action.py --list

## 落盘
`~/.local/state/fleet-ops/manual-actions.jsonl`（单行追加，永不改写）

## 与 decision_dependency 的关系
`decision_dependency.py` 会把这个文件也当作候选来源。
一条记录算候选的条件：**有 alert 字段**（说明它关联到具体告警）+ **有 by**（署名）。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

STATE = Path.home() / ".local/state/fleet-ops"
LOG = STATE / "manual-actions.jsonl"


def append(rec: dict) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def load() -> list[dict]:
    if not LOG.exists():
        return []
    out = []
    for line in LOG.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except Exception:
            continue
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="记录人工运维动作（必须署名）")
    ap.add_argument("--by", help="执行人署名（必填，未署名不算证据）")
    ap.add_argument("--target", help="作用对象（主机名 / 服务名）")
    ap.add_argument("--action", help="做了什么")
    ap.add_argument("--alert", help="关联的告警 key（如 infer-01/cpu），有它才算决策依赖候选")
    ap.add_argument("--note", default="", help="补充说明")
    ap.add_argument("--list", action="store_true", help="看最近记录")
    args = ap.parse_args()

    if args.list:
        rows = load()
        if not rows:
            print("  还没有记录。")
            return 0
        print(f"=== 人工动作记录（{len(rows)} 条）===")
        for r in rows[-15:]:
            ts = r.get("at", "?")
            link = f"  ← {r['alert']}" if r.get("alert") else ""
            print(f"  {ts[:19]}  {r.get('by','?'):<10} {r.get('target','?'):<16} "
                  f"{r.get('action','?')[:40]}{link}")
        print()
        withalert = sum(1 for r in rows if r.get("alert"))
        print(f"  其中关联告警的: {withalert} 条（只有这些能算决策依赖候选）")
        return 0

    if not args.by:
        print("[FAIL] 必须 --by <署名>。未署名的记录无法证明『有人做过』。", file=sys.stderr)
        return 2
    if not args.action:
        print("[FAIL] 必须 --action <做了什么>", file=sys.stderr)
        return 2

    rec = {
        "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ts": time.time(),
        "by": args.by,
        "target": args.target or "",
        "action": args.action,
        "alert": args.alert or "",
        "note": args.note,
        "significance": (
            "本条证明「有人依据运维中枢的观测做了决定」。"
            "署名即承担该陈述的真实性。"
        ) if args.alert else (
            "本条是一次人工动作记录（未关联告警 ⇒ 不算决策依赖候选）。"
        ),
    }
    append(rec)
    print(f"[OK] 已记录到 {LOG}")
    print(f"     {rec['at']}  by={rec['by']}  {rec['action']}")
    if args.alert:
        print(f"     关联告警: {args.alert} ⇒ 可被 decision_dependency 作为候选")
    else:
        print("     未关联告警 ⇒ 不计入决策依赖。若这是一次处置，加 --alert 重记。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
