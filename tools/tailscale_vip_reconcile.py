#!/usr/bin/env python3
"""Tailscale Service VIP transport health probe / reconcile.

默认只检查（不写入）。--reconcile 仅在 URL 出现传输层失败（超时/连接拒绝/无 HTTP 响应）时，
SSH 到注册表声明的宿主重新下发同一 Service VIP 的 `tailscale serve --bg --service=...`，
随后复测。不对 HTTP 4xx/5xx 做自动改动（那通常是后端业务/鉴权状态）。
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import shlex
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib  # type: ignore

REPO = Path(__file__).resolve().parent.parent
REGISTRY = REPO / "config" / "tailscale-service-registry.toml"
STATE_DIR = Path.home() / ".local/state/fleet-ops"

# 操作机（mobile-mac-01）上已验证的宿主控制入口；只用于 --reconcile。
HOST_CTL = {
    "home-mac-01": {
        "ssh": ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "home-mac-01"],
        "ts": ["/Users/xiamingxing/.local/bin/tailscale"],
    },
    "mobile-mac-01": {
        "ssh": ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "mobile-mac-01"],
        "ts": ["/Users/xiamingxing/.local/bin/tailscale"],
    },
    "unit-ops-01": {
        "ssh": ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "unit-ops-01"],
        "ts": ["sudo", "-n", "/usr/bin/tailscale"],
    },
    "unit-ops-02": {
        "ssh": ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "unit-ops-02"],
        "ts": ["/usr/bin/tailscale"],
    },
    "unit-net-01": {
        "ssh": ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "unit-net-01"],
        "ts": ["/usr/bin/tailscale"],
    },
    "unit-mac-04": {
        "ssh": ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "unit-mac-04"],
        "ts": ["/opt/homebrew/bin/tailscale", "--socket=/var/run/tailscale.brew.sock"],
    },
}

def load_targets(only: str = "") -> list[dict]:
    data = tomllib.loads(REGISTRY.read_text(encoding="utf-8"))
    out = []
    for s in data.get("service", []):
        if s.get("expose") != "serve":
            continue
        vip = str(s.get("vip") or "")
        if not vip.startswith("svc:"):
            continue
        if only and only not in s.get("name", ""):
            continue
        label = vip[4:]
        port = s.get("vip_port") or s.get("local_port")
        path = s.get("health_path", "/")
        proto = s.get("protocol") or "http"
        url = f"{proto}://{label}.starling-lungfish.ts.net:{port}{path}"
        svc_to = s.get("probe_timeout_s")
        try:
            svc_to = float(svc_to) if svc_to is not None else None
        except (TypeError, ValueError):
            svc_to = None
        if not svc_to or svc_to <= 0:
            svc_to = None
        out.append({
            "name": s["name"], "host": s.get("host"), "vip": vip,
            "vip_port": port, "local_port": s.get("local_port"),
            "url": url, "probe_timeout_s": svc_to,
        })
    return out

def probe(url: str, timeout: float = 6.0) -> tuple[int | None, str]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as r:
            return r.status, ""
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"

def remote_serve_cmd(target: dict) -> list[str]:
    ctl = HOST_CTL.get(target["host"])
    if not ctl:
        raise RuntimeError(f"no SSH controller mapping for host {target['host']}")
    remote = (
        " ".join(shlex.quote(x) for x in ctl["ts"])
        + " serve --bg --service=" + shlex.quote(target["vip"])
        + " --http=" + shlex.quote(str(target["vip_port"]))
        + " " + shlex.quote(f"http://127.0.0.1:{target['local_port']}")
    )
    return ctl["ssh"] + [remote]

def backend_ready(target: dict, timeout: int = 10) -> tuple[bool, str]:
    """重下发 serve 前核验目标宿主本地后端端口是否在监听。

    后端进程未监听时重发 serve 无意义，只会掩盖应用层故障并覆写配置。
    返回 (ok, detail)。
    """
    ctl = HOST_CTL.get(target["host"])
    if not ctl:
        return False, f"no SSH controller mapping for host {target['host']}"
    port = int(target["local_port"])
    remote_py = (
        "import socket,sys\n"
        "s=socket.socket();s.settimeout(4)\n"
        f"sys.exit(0 if s.connect_ex(('127.0.0.1',{port}))==0 else 1)\n"
    )
    cmd = ctl["ssh"] + ["python3", "-c", shlex.quote(remote_py)]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return False, f"backend-check exception: {type(exc).__name__}: {exc}"
    if p.returncode == 0:
        return True, "backend-listening"
    if p.returncode == 1:
        return False, f"backend-down: 127.0.0.1:{port} not listening"
    return False, f"backend-check-ssh-failed rc={p.returncode}: {(p.stderr or p.stdout).strip()[:160]}"


def reconcile(target: dict, timeout: int = 20, attempts: int = 2) -> tuple[bool, str]:
    ok_b, msg_b = backend_ready(target)
    if not ok_b:
        return False, f"skip-serve-readvertise: {msg_b}"
    last = "not attempted"
    for attempt in range(max(1, attempts)):
        try:
            cmd = remote_serve_cmd(target)
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            if p.returncode == 0:
                return True, "re-advertised"
            last = f"ssh rc={p.returncode}: {(p.stderr or p.stdout).strip()[:240]}"
        except Exception as exc:  # noqa: BLE001
            last = f"{type(exc).__name__}: {exc}"
        if attempt + 1 < max(1, attempts):
            time.sleep(1.0)
    return False, last

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只检查（默认）")
    ap.add_argument("--reconcile", action="store_true", help="仅对传输层失败的服务重下发 serve 并复测")
    ap.add_argument("--only", default="")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--quiet", action="store_true", help="只打印失败项和汇总")
    ap.add_argument("--timeout", type=float, default=6.0)
    args = ap.parse_args()
    targets = load_targets(args.only)
    lock_path = STATE_DIR / "tailscale-vip-reconcile.lock"
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    lock_fh = open(lock_path, "w")
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        if not args.json:
            print("another reconcile run holds lock; skip")
        return 0
    results = []
    failed = False
    for t in targets:
        to = t.get("probe_timeout_s") or args.timeout
        code, err = probe(t["url"], to)
        # 先重试，避免 tailnet 瞬时抖动造成假死告警/误重下发
        for _ in range(2):
            if code is not None:
                break
            time.sleep(1.0)
            code, err = probe(t["url"], to)
        row = {"name": t["name"], "host": t["host"], "url": t["url"], "http": code, "error": err, "action": "none"}
        if code is None:
            row["ok"] = False
            if args.reconcile:
                ok, msg = reconcile(t)
                row["action"] = msg
                if ok:
                    time.sleep(1.0)
                    code2 = None
                    for _ in range(3):
                        code2, err2 = probe(t["url"], to)
                        if code2 is not None:
                            break
                        time.sleep(1.0)
                    row["http_after"] = code2
                    row["error_after"] = err2
                    row["ok"] = code2 is not None
                else:
                    row["ok"] = False
            else:
                row["ok"] = False
        else:
            row["ok"] = True
        if not row["ok"]:
            failed = True
        results.append(row)
        if not args.json and not (args.quiet and row["ok"]):
            status = "OK" if row["ok"] else "DEAD"
            print(f"{status:4} {t['name']:28} {row.get('http') or '000'} {t['url']}" +
                  (f" [{row['action']}]" if row.get('action') != 'none' else ''))
    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        print(f"TOTAL={len(results)} OK={sum(1 for r in results if r['ok'])} FAIL={sum(1 for r in results if not r['ok'])}")
    return 1 if failed else 0

if __name__ == "__main__":
    sys.exit(main())
