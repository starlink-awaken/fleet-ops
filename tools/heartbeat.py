#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""心跳:任务自报(beat)与核对(check)。静默失败的解药。

  heartbeat.py beat fleet-collect [--push hk-vm]   写本机心跳;--push 同时推给外部看门狗(ssh)
  heartbeat.py check [--notify]                    核对本机负责的声明项
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import notify
from fleetlib import CONFIG, load_toml, local_host_id, state_dir


def _hb_dir() -> Path:
    d = state_dir() / "heartbeats"
    d.mkdir(parents=True, exist_ok=True)
    return d


def beat(name: str, host: str | None = None, *, now: float | None = None) -> dict:
    rec = {"name": name, "host": host or local_host_id(), "ts": time.time() if now is None else now}
    tmp = _hb_dir() / f"{name}.tmp"
    tmp.write_text(json.dumps(rec))
    tmp.replace(_hb_dir() / f"{name}.json")
    return rec


def push(rec: dict, ssh_alias: str) -> bool:
    """推给外部看门狗:远端只是落一个文件,判断逻辑在看门狗自己那边(tools/watchdog.sh)。"""
    if rec.get("host") == "unit-mac-03" and rec.get("name") == "fleet-collect" and ssh_alias in ("tencent-sv", "bd-bj"):
        identity_dir = {"tencent-sv": '/Users/xiamingxing/.ssh/work-agent-hb-tencent-sv.BHAk8PVs', "bd-bj": '/Users/xiamingxing/.ssh/work-agent-hb-bd-bj.NlP4FSzq'}[ssh_alias]
        sender = '/Users/xiamingxing/.local/share/work-agent/vps-heartbeat-writers.Rz9Bb1TP/fleet_heartbeat_sender.py'
        cmd = ["/opt/homebrew/bin/python3.13", "-I", "-B", sender, ssh_alias,
               str(_hb_dir() / "fleet-collect.json"),
               "--identity", identity_dir + "/id_ed25519",
               "--known-hosts", identity_dir + "/known_hosts"]
        try:
            return subprocess.run(cmd, timeout=22, check=False).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False
    cmd = "mkdir -p ~/.fleet-ops/hb && cat > ~/.fleet-ops/hb/%s.json" % rec["name"]
    try:
        return subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", ssh_alias, cmd],
                              input=json.dumps(rec).encode(), timeout=20, check=False,
                              capture_output=True).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def remote_notify_cmd(*args: str) -> str:
    """在 hub 上执行 notify.py 的命令行(每个参数都做 shell 转义)。"""
    return ("cd ~/Project/fleet-ops && PATH=$HOME/.local/bin:/opt/homebrew/bin:$PATH "
            + " ".join(shlex.quote(a) for a in ("uv", "run", "--script", "tools/notify.py", *args)))


def notify_via_hub(hub: str, *args: str) -> bool:
    """非 hub 机器没有自己的告警状态:告警统一交给 hub 的 notify 去重/路由/推送。"""
    try:
        return subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", hub,
                               remote_notify_cmd(*args)], timeout=60, check=False,
                              capture_output=True).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def last_seen(entry: dict) -> float | None:
    """返回该声明项最近一次心跳的时间戳;从未出现返回 None。"""
    src = entry.get("source", "")
    if src.startswith("file:"):
        p = Path(os.path.expanduser(src[5:]))
        try:
            return p.stat().st_mtime
        except OSError:
            return None
    try:
        return json.loads((_hb_dir() / f"{entry['name']}.json").read_text())["ts"]
    except (OSError, ValueError, KeyError):
        return None


def evaluate(entries: list[dict], grace: float, me: str | None, *, now: float | None = None) -> list[dict]:
    """只评估归本机负责的项。返回 [{name, ok, age, reason}]。"""
    now = time.time() if now is None else now
    out = []
    for e in entries:
        if e.get("host") != me:
            continue
        seen = last_seen(e)
        if seen is None:
            # 从未出现 ≠ 曾经跑过然后挂了:前者是"注册了但执行体没落地"的欠账(声明执行鸿沟),
            # 后者才是事故。never 标记让告警层降级 warn 并换文案,不拿 crit 叫醒人。
            out.append({"name": e["name"], "host": e["host"], "ok": False, "age": None,
                        "never": True, "reason": "从未出现(执行体未落地?)"})
            continue
        age = now - seen
        limit = e["ttl"] * grace
        out.append({"name": e["name"], "host": e["host"], "ok": age <= limit, "age": round(age),
                    "reason": "" if age <= limit else f"已 {round(age)}s 无心跳(上限 {round(limit)}s)"})
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("beat")
    b.add_argument("name")
    b.add_argument("--push", metavar="SSH_ALIAS")
    c = sub.add_parser("check")
    c.add_argument("--notify", action="store_true")
    c.add_argument("--hub", metavar="SSH_ALIAS", help="告警交给该 hub 去发(本机不是 hub 时用)")
    a = ap.parse_args()

    if a.cmd == "beat":
        rec = beat(a.name)
        if a.push and not push(rec, a.push):
            print(f"推送到 {a.push} 失败", file=sys.stderr)
            return 1
        return 0

    cfg = load_toml(CONFIG / "heartbeats.toml")
    me = local_host_id()
    if me is None:
        print("本机身份未知:设置 FLEET_OPS_HOST 或写 ~/.config/fleet-ops/host", file=sys.stderr)
        return 2
    results = evaluate(cfg["heartbeat"], cfg.get("grace", 1.5), me)
    bad = [r for r in results if not r["ok"]]
    for r in results:
        print(f"{'OK  ' if r['ok'] else 'FAIL'} {r['name']:18} {r['reason'] or ('age=%ss' % r['age'])}")
        if a.notify:
            check = f"heartbeat:{r['name']}"
            # never(从未出现) = 声明了但执行体没落地 → warn 提示不叫醒; 真超时才 crit
            sev = "warn" if r.get("never") else "crit"
            if a.hub:
                if r["ok"]:
                    notify_via_hub(a.hub, "resolve", "--host", r["host"], "--check", check)
                else:
                    notify_via_hub(a.hub, "send", "--host", r["host"], "--check", check,
                                   "--severity", sev, "--msg", f"心跳失败: {r['reason']}")
            elif r["ok"]:
                notify.resolve(r["host"], check)
            else:
                notify.send(r["host"], check, sev, f"心跳失败: {r['reason']}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
