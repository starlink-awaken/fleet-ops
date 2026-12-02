#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""统一告警入口:路由、去重冷却、tier 降级、静音、恢复、日报。

  notify.py send    --host studio-01 --check health --severity crit --msg "..."
  notify.py resolve --host studio-01 --check health
  notify.py silence studio-01/health --for 2h
  notify.py list
  notify.py recover
  notify.py digest  --hours 24
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time

from alert_lock import ALERT_EVENTS_FILENAME, key_lock, state_lock
from alert_store import ALERTS_FILENAME, JOURNAL_FILENAME, commit_locked, load_alerts, recover_locked
from fleetlib import CONFIG, load_inventory, load_toml, local_config_dir, state_dir

SEVERITIES = ("info", "warn", "crit")
SERVICE_SOURCE = "infra-ops-01"
SERVICE_HOST = re.compile(r"[a-z0-9][a-z0-9-]{0,79}")
SERVICE_LISTENER_HOSTS = frozenset({"infra-ops-01", "infra-net-01"})
SERVICE_CHECK = re.compile(r"svc:[a-z0-9][a-z0-9-]{0,79}:(?:tcp|udp|https|tls_expiry|address)")
SERVICE_EVENT_ID = re.compile(r"infra-ops-01:([0-9a-f]{32}):([1-9][0-9]{0,18})")
LOCAL_SERVICE_CHANNELS = ("log", "swiftbar")


def _paths():
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d / ALERTS_FILENAME, d / ALERT_EVENTS_FILENAME


def _commit_entry(directory, key: str, entry: dict, **fields) -> None:
    with state_lock(directory):
        commit_locked(directory, key, entry, {"key": key, **fields} if fields else None)


def recover() -> bool:
    alerts_path, _ = _paths()
    with state_lock(alerts_path.parent):
        return recover_locked(alerts_path.parent)


def _service_event_position(event_id: str) -> tuple[str, int]:
    match = SERVICE_EVENT_ID.fullmatch(event_id) if isinstance(event_id, str) else None
    if not match or int(match[2]) > (1 << 63) - 1:
        raise ValueError("Invalid service event ID")
    return match[1], int(match[2])


def _already_applied(entry: dict | None, event_id: str) -> bool:
    previous = (entry or {}).get("last_service_event_id")
    if previous is None:
        return False
    previous_stream, previous_seq = _service_event_position(previous)
    stream, seq = _service_event_position(event_id)
    if stream != previous_stream:
        raise ValueError("Service event stream changed")
    return seq <= previous_seq


def apply_service_event(host: str, check: str, action: str, message: str, event_id: str, *,
                        now: float | None = None) -> dict:
    """Apply one validated incident transition using local channels only."""
    if (not isinstance(host, str) or not SERVICE_HOST.fullmatch(host)
            or not isinstance(check, str)
            or not (SERVICE_CHECK.fullmatch(check)
                    or (host == SERVICE_SOURCE and check == "svc:feed-source")
                    or (host in SERVICE_LISTENER_HOSTS and check == "svc:listener-registration"))
            or action not in ("OPEN", "RESOLVE") or not isinstance(message, str)):
        raise ValueError("Invalid service event")
    _service_event_position(event_id)
    routes = load_toml(CONFIG / "routes.toml")
    try:
        channels = routes["severity"]["warn"]["channels"]
    except (KeyError, TypeError) as error:
        raise ValueError("Service events require the local warn route") from error
    if not isinstance(channels, list) or tuple(channels) not in (LOCAL_SERVICE_CHANNELS, LOCAL_SERVICE_CHANNELS[::-1]):
        raise ValueError("Service events require the local warn route")
    if action == "OPEN":
        return send(host, check, "warn", message, now=now, routes=routes, _service_event_id=event_id)
    return _resolve(host, check, now=now, service_event_id=event_id, message=message)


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
         hosts: list[dict] | None = None, routes: dict | None = None, deliver=run_external,
         _service_event_id: str | None = None) -> dict:
    """返回 {action, effective_severity, key, delivered, delivery_status}。

    sent 只表示所有要求的通道成功;delivery_failed 保留失败结果。
    失败按 routes.retry_seconds(默认 60 秒)节流为 retry_cooldown,
    成功仍用 cooldown_seconds;静音为 silenced。重试会重新尝试全部通道。
    """
    alerts_path, _ = _paths()
    directory = alerts_path.parent
    key = f"{host}/{check}"
    with key_lock(directory, key):
        now = time.time() if now is None else now
        routes = routes or load_toml(CONFIG / "routes.toml")
        # With the key locked, there is no new pending write for this key.
        # The ordinary path keeps the atomic read independent of log rotation.
        try:
            (directory / JOURNAL_FILENAME).lstat()
        except FileNotFoundError:
            pass
        else:
            with state_lock(directory):
                recover_locked(directory)
        prev = load_alerts(alerts_path, for_write=True).get(key)
        if _service_event_id is not None and _already_applied(prev, _service_event_id):
            return {"action": "duplicate", "key": key}

        eff = severity
        note = ""
        if severity == "crit":
            tier = tier_of(host, hosts)
            # push_checks 白名单(2026-11-10 出口冗余方案阶段0): 检查级特例直推, 不随 tier 降级
            # (bot-01=T2 的 egress crit 是全队级事件——出口断=实验网失联, 不降级)
            push_checks = routes.get("policy", {}).get("push_checks", [])
            if check not in push_checks and tier is not None and tier not in routes["policy"]["push_tiers"]:
                eff, note = "warn", f"tier {tier} 不推送,crit 降级为 warn"

        firing_same = prev and prev.get("status") == "firing"
        entry = {"host": host, "check": check, "severity": eff, "msg": msg, "status": "firing",
                 "first_ts": prev["first_ts"] if firing_same else now,
                 "last_ts": now, "count": (prev["count"] + 1) if firing_same else 1,
                 "last_sent_ts": prev.get("last_sent_ts", 0) if prev else 0,
                 "silenced_until": prev.get("silenced_until", 0) if prev else 0,
                 "delivery_status": "pending", "delivery_severity": None, "last_attempt_ts": None,
                 "delivery_attempts": 0, "delivered": []}
        marker = _service_event_id or (prev or {}).get("last_service_event_id")
        if marker is not None:
            entry["last_service_event_id"] = marker
        source = {"source_event_id": _service_event_id} if _service_event_id is not None else {}
        if firing_same:
            # 旧状态没有独立的投递结果。保留其正时间戳冷却,但不把零哨兵当成功。
            entry.update(delivery_status=prev.get("delivery_status", "legacy" if entry["last_sent_ts"] > 0 else "pending"),
                         delivery_severity=prev.get("delivery_severity", prev["severity"]),
                         last_attempt_ts=prev.get("last_attempt_ts"),
                         delivery_attempts=prev.get("delivery_attempts", 0),
                         delivered=prev.get("delivered", []))

        if entry["silenced_until"] > now:
            _commit_entry(directory, key, entry,
                          ts=now, severity=eff, action="silenced", msg=msg, **source)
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
            receipt = dict(ts=now, severity=eff, action=action, msg=msg, **source) if source else {}
            _commit_entry(directory, key, entry, **receipt)
            return {"action": action, "effective_severity": eff, "key": key, "delivered": [],
                    "delivery_status": entry["delivery_status"]}

        delivered = []
        succeeded = True
        title = f"[{eff.upper()}] {host}/{check}"
        channels = LOCAL_SERVICE_CHANNELS if _service_event_id is not None else routes["severity"][eff]["channels"]
        for ch in channels:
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
        _commit_entry(directory, key, entry, ts=now, severity=eff, action=action, msg=msg,
                      delivered=delivered, delivery_status=entry["delivery_status"],
                      last_attempt_ts=now, delivery_severity=eff, delivery_attempts=entry["delivery_attempts"],
                      **source, **({"note": note} if note else {}))
        return {"action": action, "effective_severity": eff, "key": key, "delivered": delivered,
                "delivery_status": entry["delivery_status"]}


def resolve(host: str, check: str, *, now: float | None = None) -> bool:
    return _resolve(host, check, now=now)["action"] == "resolved"


def _inactive_entry(host: str, check: str, now: float) -> dict:
    return {"host": host, "check": check, "severity": "info", "msg": "", "status": "resolved",
            "first_ts": now, "last_ts": now, "count": 0, "last_sent_ts": 0}


def _resolve(host: str, check: str, *, now: float | None, service_event_id: str | None = None,
             message: str = "") -> dict:
    alerts_path, _ = _paths()
    directory = alerts_path.parent
    key = f"{host}/{check}"
    with key_lock(directory, key), state_lock(directory):
        recover_locked(directory)
        now = time.time() if now is None else now
        entry = load_alerts(alerts_path, for_write=True).get(key)
        if service_event_id is not None and _already_applied(entry, service_event_id):
            return {"action": "duplicate", "key": key}
        firing = bool(entry and entry.get("status") == "firing")
        action = "resolved" if firing else "no_change"
        if not firing and service_event_id is None:
            return {"action": action, "key": key}
        if not entry:
            entry = _inactive_entry(host, check, now)
        if firing:
            entry.update(status="resolved", resolved_ts=now)
        event = dict(ts=now, key=key, severity="info", action=action)
        if service_event_id is not None:
            entry["last_service_event_id"] = service_event_id
            event.update(source_event_id=service_event_id, msg=message)
        commit_locked(directory, key, entry, event)
        return {"action": action, "key": key}


def silence(key: str, seconds: int, *, now: float | None = None) -> None:
    alerts_path, _ = _paths()
    directory = alerts_path.parent
    with key_lock(directory, key), state_lock(directory):
        recover_locked(directory)
        now = time.time() if now is None else now
        entry = load_alerts(alerts_path, for_write=True).get(key)
        if entry is None:
            parts = key.split("/")
            entry = _inactive_entry(parts[0], parts[-1], now)
        entry["silenced_until"] = now + seconds
        event = dict(ts=now, key=key, severity="info", action="silence", seconds=seconds)
        commit_locked(directory, key, entry, event)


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
    sub.add_parser("recover")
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
    elif a.cmd == "recover":
        print(json.dumps({"recovered": recover()}))
    elif a.cmd == "list":
        alerts_path, _ = _paths()
        for k, v in sorted(load_alerts(alerts_path).items()):
            if v.get("status") == "firing":
                print(f"{v['severity']:5} {k}  x{v['count']}  {v['msg']}")
    elif a.cmd == "digest":
        for ev in digest(a.hours):
            print(json.dumps(ev, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
