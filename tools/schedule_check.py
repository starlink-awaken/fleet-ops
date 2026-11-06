#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""调度清单对账: config/schedule.toml(真源) vs 实机 launchd plist, 漂移即告警。

  schedule_check.py [--notify] [--json]     本机视角对账(每台机器只核对自己 host 的条目)
  schedule_check.py --remote <host>         经 ssh 核对远端机器的 plist

设计: 只读不改 —— 对账器绝不落 plist(生成/修复是 inventory_gen 域的事, 避免一个工具两张皮)。
挂进 cycle.sh 每小时分支, 与 drift_check/v6_exposure 同节拍。
"""
from __future__ import annotations

import argparse
import json
import plistlib
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from fleetlib import REPO, load_toml, local_host_id  # noqa: E402

import notify  # noqa: E402

AGENT_DIR = Path.home() / "Library/LaunchAgents"


def parse_kind(kind: str) -> dict:
    """interval:300 / daily:8:00 / minutes:0,30(每小时这些分钟) → plist 期望字段。"""
    typ, _, val = kind.partition(":")
    if typ == "interval":
        return {"StartInterval": int(val)}
    if typ == "minutes":
        return {"StartCalendarInterval": [{"Minute": int(m)} for m in val.split(",")]}
    h, _, m = val.partition(":")
    return {"StartCalendarInterval": {"Hour": int(h), "Minute": int(m)}}


def expected_label(name: str) -> str:
    return f"com.fleetops.{name}"


def check_host(jobs: list[dict], host_id: str, agent_dir: Path = AGENT_DIR,
               plist_loader=None) -> list[dict]:
    """核对一台机器: 返回 findings[{kind, key, severity, msg}]。plist_loader 注入用于测试。"""
    findings = []
    mine = [j for j in jobs if j["host"] == host_id and j["name"] != "sqlite-backup"]
    # sqlite-backup 是 release 沙盒 runner(CentOS 域外产物), 只在有 plist 时核对
    mine += [j for j in jobs if j["host"] == host_id and j["name"] == "sqlite-backup"
             and (agent_dir / f"com.fleetops.sqlite-backup.plist").exists()]
    plist_loader = plist_loader or (lambda p: plistlib.loads(p.read_bytes()) if p.exists() else None)
    for j in mine:
        p = agent_dir / f"com.fleetops.{j['name']}.plist"
        d = plist_loader(p)
        if d is None:
            findings.append({"kind": "schedule-missing", "key": j["name"], "severity": "warn",
                             "msg": f"{j['name']} 已声明但 {p.name} 不存在(任务停了?)"})
            continue
        want = parse_kind(j["kind"])
        # 逐字段直比(StartCalendarInterval 可能是 dict 或 list[dict], 都按相等口径)
        ok_sched = all(d.get(k) == v for k, v in want.items())
        # 参数核对: plist 的 ProgramArguments 应包含 cmd 里的工具名
        args = " ".join(d.get("ProgramArguments", []))
        tool = j["cmd"].split(" ")[-1].split("/")[-1]
        if not ok_sched or tool not in args:
            findings.append({"kind": "schedule-drift", "key": j["name"], "severity": "warn",
                             "msg": f"{j['name']} plist 与 schedule.toml 漂移(声明 {j['kind']}/{tool}, "
                                    f"实机 {d.get('StartCalendarInterval') or d.get('StartInterval')}/args含{tool}:{tool in args})"})
    return findings


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--notify", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--remote", metavar="SSH_ALIAS")
    a = ap.parse_args()

    jobs = load_toml(REPO / "config" / "schedule.toml").get("job", [])
    if a.remote:
        print(f"远端核对 {a.remote} 未实装(本版只对账本机), 用 ssh 手查", file=sys.stderr)
        return 2
    host_id = local_host_id()
    if host_id is None:
        print("本机身份未知(FLEET_OPS_HOST / ~/.config/fleet-ops/host)", file=sys.stderr)
        return 2
    findings = check_host(jobs, host_id)
    out = {"ts": time.time(), "host": host_id, "findings": findings}
    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        for f in findings:
            print(f"{'⚠️ ' if f['severity'] == 'warn' else 'ℹ️ '} {f['msg']}")
        if not findings:
            print(f"✅ {host_id} 调度与 schedule.toml 一致 ({len(jobs)} 条声明)")
    if a.notify:
        for f in findings:
            notify.send("fleet", f"schedule-{f['kind']}-{f['key']}", f["severity"], f["msg"])
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
