#!/usr/bin/env python3
"""安全维护窗口工具：用 AM 既有 MaintenanceMode inhibit 规则做「自动到期」的全局告警抑制。

安全设计：
- 强制设置 endsAt（到期 AM 自动清除标记告警、自动恢复告警，不靠人记着手动关）；
- 时长范围默认 5m..240m，超过 240m 必须显式 --allow-long；
- 默认 --dry-run（只打印将发送的 payload，不发任何请求），实际写入须显式 --apply；
- 凭据从 0600 文件读取且绝不打印，禁用环境代理直连。
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_AM_URL = "http://genesis-alertmanager.starling-lungfish.ts.net:9093"
CRED_DIR = Path.home() / ".config" / "genesis"
MAINT_LABEL = "maintenance-window"


def parse_duration(text: str) -> int:
    s = (text or "").strip().lower()
    mult = 1
    if s.endswith("m"):
        mult, s = 60, s[:-1]
    elif s.endswith("h"):
        mult, s = 3600, s[:-1]
    elif s.endswith("s"):
        mult, s = 1, s[:-1]
    seconds = int(float(s) * mult)
    if seconds <= 0:
        raise ValueError("时长必须为正整数")
    return seconds


def build_maintenance_alerts(mode: str, now: float, duration_s: int | None = None) -> list[dict]:
    from datetime import datetime, timezone
    def iso(ts: float) -> str:
        return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    if mode == "end":
        return [{
            "labels": {"alertname": "MaintenanceMode", "instance": MAINT_LABEL, "severity": "info"},
            "startsAt": iso(now - 3600),
            "endsAt": iso(now - 10),
            "annotations": {"summary": "维护窗口手动提前结束"},
        }]
    assert duration_s is not None
    return [{
        "labels": {"alertname": "MaintenanceMode", "instance": MAINT_LABEL, "severity": "info"},
        "startsAt": iso(now),
        "endsAt": iso(now + duration_s),
        "annotations": {"summary": f"维护窗口自动到期保护（{duration_s}s 后自动恢复告警）"},
    }]


def _open_json(req: urllib.request.Request, timeout: float = 10.0) -> object:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8")
        return json.loads(body) if body.strip() else []


def _request(am_url: str, method: str, path: str, payload: object | None = None) -> tuple[int, object]:
    user = (CRED_DIR / "prometheus-am.username").read_text(encoding="utf-8").strip()
    pw = (CRED_DIR / "prometheus-am.password").read_text(encoding="utf-8").strip()
    token = base64.b64encode(f"{user}:{pw}".encode("utf-8")).decode("ascii")
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        am_url.rstrip("/") + path, data=data, method=method,
        headers={"Authorization": f"Basic {token}", "Content-Type": "application/json"},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=10.0) as resp:
        raw = resp.read().decode("utf-8")
        return resp.status, (json.loads(raw) if raw.strip() else [])


def active_maintenance(am_url: str, now: float) -> list[dict]:
    path = "/api/v2/alerts?filter=" + urllib.parse.quote('alertname="MaintenanceMode"')
    alerts = _request(am_url, "GET", path)[1]
    out = []
    for a in alerts if isinstance(alerts, list) else []:
        lbl = (a or {}).get("labels") or {}
        if lbl.get("alertname") == "MaintenanceMode":
            ends = a.get("endsAt")
            out.append({"instance": lbl.get("instance"), "endsAt": ends, "state": (a.get("status") or {}).get("state")})
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="安全的 Alertmanager 维护窗口（自动到期抑制，防永久静默）")
    ap.add_argument("--duration", default="30m", help="维护时长（如 15m / 1h，默认 30m）")
    ap.add_argument("--allow-long", action="store_true", help="允许超过 240m 的维护时长")
    ap.add_argument("--status", action="store_true", help="只读查看当前活跃 MaintenanceMode 标记")
    ap.add_argument("--end", action="store_true", help="提前结束维护窗口（需配合 --apply 才发送）")
    ap.add_argument("--apply", action="store_true", help="实际写入 AM（默认 dry-run 只打印不发送）")
    ap.add_argument("--am-url", default=os.environ.get("ALERTMANAGER_URL", DEFAULT_AM_URL))
    args = ap.parse_args()

    now = time.time()
    if args.status:
        try:
            act = active_maintenance(args.am_url, now)
        except Exception as exc:
            print(json.dumps({"ok": False, "error": type(exc).__name__}, ensure_ascii=False))
            return 1
        print(json.dumps({"ok": True, "active_maintenance_count": len(act), "alerts": act}, ensure_ascii=False))
        return 0

    if args.end:
        payload = build_maintenance_alerts("end", now)
    else:
        try:
            dur = parse_duration(args.duration)
        except ValueError as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 2
        if dur < 300:
            print(json.dumps({"ok": False, "error": "维护时长不得小于 300s(5m)"}, ensure_ascii=False))
            return 2
        if dur > 240 * 60 and not args.allow_long:
            print(json.dumps({"ok": False, "error": "维护时长超过 240m 需显式加 --allow-long（防长时间静默掩盖故障）"}, ensure_ascii=False))
            return 2
        payload = build_maintenance_alerts("start", now, dur)

    if not args.apply:
        print(json.dumps({"ok": True, "dry_run": True, "sent": False, "payload": payload}, ensure_ascii=False))
        return 0
    try:
        code, _ = _request(args.am_url, "POST", "/api/v2/alerts", payload)
    except Exception as exc:
        print(json.dumps({"ok": False, "applied": False, "error": type(exc).__name__}, ensure_ascii=False))
        return 1
    ok = 200 <= code < 300
    print(json.dumps({"ok": ok, "dry_run": False, "applied": ok, "http_code": code}, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
