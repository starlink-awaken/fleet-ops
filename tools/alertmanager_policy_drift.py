#!/usr/bin/env python3
"""只读核对 Alertmanager 线上脱敏策略快照与仓内 deploy/alertmanager-config/ 快照是否一致。

- 通过 AM API `/api/v2/status` 的 `config.original`（AM 官方已将敏感 url 脱敏为 <secret>）只读拉取；
- 凭据从 0600 文件读取，绝不打印；禁用环境代理直连；
- 快照中若出现非 `<secret>` 的真实 url 值立即判不安全拒绝通过（防误贴明文 token 入库）。
退出码 0：一致且快照干净；1：策略漂移、快照含明文 URL 或 AM API 拉取失败。
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SNAPSHOT = ROOT / "deploy" / "alertmanager-config" / "alertmanager.snapshot.yml"
DEFAULT_AM_URL = "http://genesis-alertmanager.starling-lungfish.ts.net:9093"
CRED_DIR = Path.home() / ".config" / "genesis"


def _non_secret_urls(text: str) -> list[str]:
    bad = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("url:"):
            val = s.split(":", 1)[1].strip().strip('"').strip("'")
            if val != "<secret>":
                bad.append(val[:12] + "...")
    return bad


def fetch_am_original(am_url: str, timeout: float = 10.0) -> str:
    user = (CRED_DIR / "prometheus-am.username").read_text(encoding="utf-8").strip()
    pw = (CRED_DIR / "prometheus-am.password").read_text(encoding="utf-8").strip()
    token = base64.b64encode(f"{user}:{pw}".encode("utf-8")).decode("ascii")
    req = urllib.request.Request(am_url.rstrip("/") + "/api/v2/status", headers={"Authorization": f"Basic {token}"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    orig = (data.get("config") or {}).get("original")
    if not isinstance(orig, str) or not orig.strip():
        raise RuntimeError("AM status 返回缺少 config.original")
    return orig


def check(live_original: str, snap_path: Path = SNAPSHOT) -> dict:
    issues = []
    try:
        snap_text = snap_path.read_text(encoding="utf-8")
    except OSError as exc:
        return {"ok": False, "issues": [{"type": "snapshot_unreadable", "error": type(exc).__name__}]}
    bad_urls = _non_secret_urls(snap_text) + _non_secret_urls(live_original)
    if bad_urls:
        issues.append({"type": "non_redacted_url_in_snapshot", "count": len(bad_urls)})
    if snap_text != live_original:
        issues.append({"type": "policy_mismatch"})
    return {"ok": not issues, "issues": issues}


def main() -> int:
    ap = argparse.ArgumentParser(description="只读核对 Alertmanager 路由/抑制策略漂移")
    ap.add_argument("--am-url", default=os.environ.get("ALERTMANAGER_URL", DEFAULT_AM_URL))
    args = ap.parse_args()
    try:
        live = fetch_am_original(args.am_url)
    except Exception as exc:
        print(json.dumps({"ok": False, "issues": [{"type": "am_fetch_failed", "error": type(exc).__name__}]}, ensure_ascii=False))
        return 1
    res = check(live)
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
