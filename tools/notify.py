#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""统一告警入口:路由、去重冷却、tier 降级、静音、恢复、日报。

  notify.py send    --host studio-01 --check health --severity crit --msg "..."
  notify.py resolve --host studio-01 --check health
  notify.py silence studio-01/health --for 2h
  notify.py list
  notify.py digest  --hours 24
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time

from fleetlib import CONFIG, load_inventory, load_toml, local_config_dir, state_dir

SEVERITIES = ("info", "warn", "crit")


def _paths():
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d / "alerts.json", d / "events.jsonl"


def _load_alerts(path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _save_alerts(path, alerts: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(alerts, ensure_ascii=False, indent=2, sort_keys=True))
    tmp.replace(path)


def _event(events_path, **fields) -> None:
    with open(events_path, "a") as fh:
        fh.write(json.dumps(fields, ensure_ascii=False) + "\n")


def parse_duration(text: str) -> int:
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    if text[-1] in units:
        return int(float(text[:-1]) * units[text[-1]])
    return int(text)


def tier_of(host: str, hosts: list[dict] | None = None) -> str | None:
    hosts = hosts if hosts is not None else load_inventory()
    for h in hosts:
        if host == h["id"] or host in h.get("aliases", []):
            return h["tier"]
    return None


def run_external(name: str, title: str, body: str) -> str:
    """执行本机配置的外部通道。命令以 argv 方式执行(不经 shell),占位符 {title}/{body}。

    有些脚本无论成败都返回 0、只在输出里打标记(例如 clash-notify.sh 打 ✅/❌),
    这种通道配置 ok_match:stdout 里必须包含该子串才算成功,否则记为 failed。
    """
    cfg_path = local_config_dir() / "channels.toml"
    try:
        ch = load_toml(cfg_path)[name]
        argv = ch["argv"]
    except (OSError, KeyError):
        return f"{name}-unconfigured"
    argv = [a.replace("{title}", title).replace("{body}", body) for a in argv]
    try:
        r = subprocess.run(argv, timeout=20, check=False, capture_output=True, text=True)
    except (OSError, subprocess.SubprocessError):
        return f"{name}-error"
    if r.returncode != 0:
        return f"{name}-rc{r.returncode}"
    marker = ch.get("ok_match")
    if marker and marker not in r.stdout:
        return f"{name}-failed"
    return f"{name}-ok"


def send(host: str, check: str, severity: str, msg: str, *, now: float | None = None,
         hosts: list[dict] | None = None, routes: dict | None = None, deliver=run_external) -> dict:
    """返回 {action, effective_severity, key, delivered, delivery_status}。

    sent 只表示所有要求的通道成功;delivery_failed 保留失败结果。
    失败按 routes.retry_seconds(默认 60 秒)节流为 retry_cooldown,
    成功仍用 cooldown_seconds;静音为 silenced。重试会重新尝试全部通道。
    """
    now = time.time() if now is None else now
    routes = routes or load_toml(CONFIG / "routes.toml")
    alerts_path, events_path = _paths()
    alerts = _load_alerts(alerts_path)
    key = f"{host}/{check}"

    eff = severity
    note = ""
    if severity == "crit":
        tier = tier_of(host, hosts)
        # push_checks 白名单(2026-11-10 出口冗余方案阶段0): 检查级特例直推, 不随 tier 降级
        # (bot-01=T2 的 egress crit 是全队级事件——出口断=实验网失联, 不降级)
        push_checks = routes.get("policy", {}).get("push_checks", [])
        if check not in push_checks and tier is not None and tier not in routes["policy"]["push_tiers"]:
            eff, note = "warn", f"tier {tier} 不推送,crit 降级为 warn"

    prev = alerts.get(key)
    firing_same = prev and prev.get("status") == "firing"
    entry = {"host": host, "check": check, "severity": eff, "msg": msg, "status": "firing",
             "first_ts": prev["first_ts"] if firing_same else now,
             "last_ts": now, "count": (prev["count"] + 1) if firing_same else 1,
             "last_sent_ts": prev.get("last_sent_ts", 0) if prev else 0,
             "silenced_until": prev.get("silenced_until", 0) if prev else 0,
             "delivery_status": "pending", "delivery_severity": None, "last_attempt_ts": None,
             "delivery_attempts": 0, "delivered": []}
    if firing_same:
        # 旧状态没有独立的投递结果。保留其正时间戳冷却,但不把零哨兵当成功。
        entry.update(delivery_status=prev.get("delivery_status", "legacy" if entry["last_sent_ts"] > 0 else "pending"),
                     delivery_severity=prev.get("delivery_severity", prev["severity"]),
                     last_attempt_ts=prev.get("last_attempt_ts"),
                     delivery_attempts=prev.get("delivery_attempts", 0),
                     delivered=prev.get("delivered", []))

    if entry["silenced_until"] > now:
        alerts[key] = entry
        _save_alerts(alerts_path, alerts)
        _event(events_path, ts=now, key=key, severity=eff, action="silenced", msg=msg)
        return {"action": "silenced", "effective_severity": eff, "key": key, "delivered": [],
                "delivery_status": entry["delivery_status"]}

    # 静音期间 severity 仍跟踪当前告警,冷却只能参照上次真实尝试的严重度。
    attempted_severity = entry["delivery_severity"]
    escalated = firing_same and (attempted_severity is None or
                                SEVERITIES.index(eff) > SEVERITIES.index(attempted_severity))
    cooldown = routes["cooldown_seconds"][eff]
    action = None
    if firing_same and not escalated:
        if entry["delivery_status"] == "failed":
            last_attempt = entry["last_attempt_ts"]
            if last_attempt is not None and now - last_attempt < routes.get("retry_seconds", 60):
                action = "retry_cooldown"
        elif entry["delivery_status"] in ("delivered", "legacy") and now - entry["last_sent_ts"] < cooldown:
            action = "cooldown"
    if action:
        alerts[key] = entry
        _save_alerts(alerts_path, alerts)
        return {"action": action, "effective_severity": eff, "key": key, "delivered": [],
                "delivery_status": entry["delivery_status"]}

    delivered = []
    succeeded = True
    title = f"[{eff.upper()}] {host}/{check}"
    for ch in routes["severity"][eff]["channels"]:
        if ch in ("log", "swiftbar"):
            delivered.append(ch)
        else:
            try:
                result = deliver(ch, title, msg)
            except Exception:
                # 单通道异常不能丢失本次尝试或阻断后续通道;不记录可能含秘密的异常正文。
                result = f"{ch}-error"
            if not isinstance(result, str):
                result = f"{ch}-error"
            delivered.append(result)
            succeeded = succeeded and result == f"{ch}-ok"
    entry.update(last_attempt_ts=now, delivery_severity=eff, delivery_attempts=entry["delivery_attempts"] + 1,
                 delivery_status="delivered" if succeeded else "failed", delivered=delivered)
    if succeeded:
        entry["last_sent_ts"] = now
    action = "sent" if succeeded else "delivery_failed"
    alerts[key] = entry
    _save_alerts(alerts_path, alerts)
    _event(events_path, ts=now, key=key, severity=eff, action=action, msg=msg,
           delivered=delivered, delivery_status=entry["delivery_status"],
           last_attempt_ts=now, delivery_severity=eff, delivery_attempts=entry["delivery_attempts"],
           **({"note": note} if note else {}))
    return {"action": action, "effective_severity": eff, "key": key, "delivered": delivered,
            "delivery_status": entry["delivery_status"]}


def resolve(host: str, check: str, *, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    alerts_path, events_path = _paths()
    alerts = _load_alerts(alerts_path)
    key = f"{host}/{check}"
    if key not in alerts or alerts[key].get("status") != "firing":
        return False
    alerts[key].update(status="resolved", resolved_ts=now)
    _save_alerts(alerts_path, alerts)
    _event(events_path, ts=now, key=key, severity="info", action="resolved")
    return True


def silence(key: str, seconds: int, *, now: float | None = None) -> None:
    now = time.time() if now is None else now
    alerts_path, events_path = _paths()
    alerts = _load_alerts(alerts_path)
    alerts.setdefault(key, {"host": key.split("/")[0], "check": key.split("/")[-1], "severity": "info",
                            "msg": "", "status": "resolved", "first_ts": now, "last_ts": now,
                            "count": 0, "last_sent_ts": 0})
    alerts[key]["silenced_until"] = now + seconds
    _save_alerts(alerts_path, alerts)
    _event(events_path, ts=now, key=key, severity="info", action="silence", seconds=seconds)


def digest(hours: float, *, now: float | None = None) -> list[dict]:
    now = time.time() if now is None else now
    _, events_path = _paths()
    if not events_path.exists():
        return []
    cutoff = now - hours * 3600
    out = []
    for line in events_path.read_text().splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("ts", 0) >= cutoff:
            out.append(ev)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("send")
    s.add_argument("--host", required=True)
    s.add_argument("--check", required=True)
    s.add_argument("--severity", choices=SEVERITIES, required=True)
    s.add_argument("--msg", required=True)
    r = sub.add_parser("resolve")
    r.add_argument("--host", required=True)
    r.add_argument("--check", required=True)
    z = sub.add_parser("silence")
    z.add_argument("key")
    z.add_argument("--for", dest="duration", default="1h")
    sub.add_parser("list")
    d = sub.add_parser("digest")
    d.add_argument("--hours", type=float, default=24)
    a = ap.parse_args()

    if a.cmd == "send":
        result = send(a.host, a.check, a.severity, a.msg)
        print(json.dumps(result, ensure_ascii=False))
        return 1 if result["action"] in ("delivery_failed", "retry_cooldown") else 0
    elif a.cmd == "resolve":
        print("resolved" if resolve(a.host, a.check) else "not-firing")
    elif a.cmd == "silence":
        silence(a.key, parse_duration(a.duration))
        print(f"silenced {a.key} for {a.duration}")
    elif a.cmd == "list":
        alerts_path, _ = _paths()
        for k, v in sorted(_load_alerts(alerts_path).items()):
            if v.get("status") == "firing":
                print(f"{v['severity']:5} {k}  x{v['count']}  {v['msg']}")
    elif a.cmd == "digest":
        for ev in digest(a.hours):
            print(json.dumps(ev, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
