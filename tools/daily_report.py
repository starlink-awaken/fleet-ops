#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""fleet 日报: 昨日 24h 的可用率/告警/安全角汇总, 推送到 ntfy(手机异步看)。

  daily_report.py            生成并推送(给 LaunchAgent 每日 08:00 调)
  daily_report.py --dry-run  只打印不推送

数据源(全部本地已有, 零新采集): history.jsonl(每轮 up 快照→可用率)、
events.jsonl(告警事件流)、state.json(当前水位/暴破)。ntfy topic 在
~/.config/fleet-ops/ntfy-topic(600, 从看门狗 VPS 同步, 不入仓)。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from fleetlib import state_dir


def read_jsonl(path: Path, since: float) -> list[dict]:
    rows = []
    try:
        for line in path.read_text().splitlines():
            try:
                r = json.loads(line)
                if r.get("ts", 0) >= since:
                    rows.append(r)
            except ValueError:
                continue
    except OSError:
        pass
    return rows


def build(now: float) -> str:
    since = now - 86400
    d = state_dir()

    # 可用率: history.jsonl 每轮记录 up 机器集合, 机器出现率 = 可用率
    hist = read_jsonl(d / "history.jsonl", since)
    per_host: dict[str, int] = {}
    rounds = 0
    for row in hist:
        rounds += 1
        for hid in row:
            if hid != "ts":
                per_host[hid] = per_host.get(hid, 0) + 1
    avail = {h: c / rounds for h, c in per_host.items() if c >= max(2, rounds // 4)} if rounds else {}

    # 告警事件: events.jsonl 里 action=sent 的(真正推送过的), 按 key 计数
    events = [r for r in read_jsonl(d / "events.jsonl", since) if r.get("action") == "sent"]
    by_key: dict[str, dict] = {}
    for e in events:
        k = e.get("key", "?")
        by_key.setdefault(k, {"n": 0, "sev": e.get("severity", "?"), "msg": e.get("msg", "")[:40]})
        by_key[k]["n"] += 1

    # 当前快照: 水位 top + 暴破 top
    state = {}
    try:
        state = json.loads((d / "state.json").read_text())
    except (OSError, ValueError):
        pass
    hosts = state.get("hosts", {})
    disks = sorted((h.get("disk_used_pct", 0), k) for k, h in hosts.items() if h.get("state") == "up")[-3:]
    brutes = sorted(((h.get("sshbrute_today", 0), k) for k, h in hosts.items()), reverse=True)[:3]

    lines = []
    # 到期哨兵: tencent-light-01 (12 月到期, 撤收清单见 hosts.toml notes / fleet.yaml)。
    # 12-01 起每天置顶提醒; 剩 7 天升级措辞。到期后机器销毁, 本块随撤收清单一起删。
    import datetime
    expiry = datetime.date(time.localtime(now).tm_year, 12, 15)
    days_left = (expiry - datetime.date.fromtimestamp(now)).days
    if 0 <= days_left <= 14:
        prefix = "🔴 最后冲刺" if days_left <= 7 else "🟡 到期倒计时"
        lines.append(f"{prefix}: tencent-light-01 轻量机剩 {days_left} 天 —— 撤 derp-light(DNS+ACL 903+看门狗) / "
                     f"vantages+watchdog 移除 / 备份迁移, 清单见 hosts.toml notes")
    if rounds:
        total = len(avail)
        full = sum(1 for v in avail.values() if v >= 0.95)
        lines.append(f"📊 可用率: {full}/{total} 台 ≥95% (近24h {rounds} 轮采样)")
        worst = sorted(avail.items(), key=lambda kv: kv[1])[:3]
        for h, v in worst:
            if v < 0.95:
                lines.append(f"  ⚠️ {h}: {v:.0%}")
    if by_key:
        lines.append(f"🚨 告警 {len(by_key)} 项 {sum(v['n'] for v in by_key.values())} 次:")
        for k, v in sorted(by_key.items(), key=lambda kv: -kv[1]["n"])[:5]:
            lines.append(f"  {v['sev']:<4} {k} ×{v['n']}  {v['msg']}")
    else:
        lines.append("🚨 告警: 24h 无推送事件 ✅")
    if brutes and brutes[0][0]:
        lines.append("🧨 暴破Top: " + " ".join(f"{h}={n}" for n, h in brutes if n))
    if disks:
        lines.append("💾 磁盘Top: " + " ".join(f"{h}={v:.0f}%" for v, h in disks[::-1]))
    return "\n".join(lines) or "日报无数据(history/events 为空?)"


def push(body: str) -> bool:
    conf = Path.home() / ".config/fleet-ops/ntfy-topic"
    try:
        topic = conf.read_text().strip()
    except OSError:
        print(f"缺 {conf}, 不推送", file=sys.stderr)
        return False
    r = subprocess.run(["curl", "-fsS", "--max-time", "15", "-H", "Title: fleet-日报",
                        "-H", "Tags: newspaper", "--data-binary", body,
                        f"https://ntfy.sh/{topic}"], capture_output=True)
    return r.returncode == 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    body = build(time.time())
    print(body)
    if not a.dry_run:
        ok = push(body)
        print(f"\n推送: {'✅' if ok else '❌'}")
        return 0 if ok else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
