#!/usr/bin/env python3
"""只读巡检 Tailscale 控制面 SOCKS5 中转链路与依赖它的三台 Linux tailscaled。

背景与拓扑真源：deploy/ts-socks5-relay/README.md。
- unit-ops-01 上常驻 ts-relay-tunnel.service（ssh -D 到云 VPS），监听 127.0.0.1:11080 与 LAN 192.168.77.31:11080；
- unit-ops-01 的 tailscaled 使用 ALL_PROXY=socks5://127.0.0.1:11080；
- unit-net-01、genesis-obs-01 的 tailscaled 使用 ALL_PROXY=socks5://192.168.77.31:11080。

安全纪律：远端脚本只执行读取类命令（systemctl is-active/is-enabled/show、ss、tailscale status、curl），
绝不重启/停止/改配置；本工具不写远端任何文件。
"""
from __future__ import annotations

import argparse
import fcntl
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DEFAULT_STATE_DIR = Path.home() / ".local/state/fleet-ops"

HOSTS = {
    "unit-ops-01": {
        "ssh_target": "ops@192.168.77.31",
        "use_jump": True,
        "expected_all_proxy": "socks5://127.0.0.1:11080",
        "check_tunnel_service": True,
        "local_socks5": "127.0.0.1:11080",
    },
    "unit-net-01": {
        "ssh_target": "ops@192.168.77.237",
        "use_jump": True,
        "expected_all_proxy": "socks5://192.168.77.31:11080",
        "check_tunnel_service": False,
        "local_socks5": "192.168.77.31:11080",
    },
    "genesis-obs-01": {
        "ssh_target": "root@192.168.77.207",
        "host_key_alias": "genesis-obs-01",
        "use_jump": True,
        "expected_all_proxy": "socks5://192.168.77.31:11080",
        "check_tunnel_service": False,
        "local_socks5": "192.168.77.31:11080",
    },
}

REMOTE_SCRIPT = r'''
import json, subprocess

def run(cmd, timeout=12):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout.strip(), r.stderr.strip()
    except Exception as exc:
        return 99, "", type(exc).__name__

def kv_env():
    _, out, _ = run(["systemctl", "show", "tailscaled", "-p", "Environment", "--value"])
    return out

out = {}
out["ts_active_rc"], out["ts_active"], _ = run(["systemctl", "is-active", "tailscaled"])
out["ts_env"] = kv_env()
out["tailscale_status_json"] = run(["tailscale", "status", "--json"])[1]
_, out["ss_listen"], _ = run(["ss", "-ltn"])
rc, body, _ = run(["curl", "--noproxy", "", "--socks5-hostname", "__LOCAL_SOCKS5__", "-s", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "10", "https://controlplane.tailscale.com/key"], timeout=15)
out["socks5_http_rc"], out["socks5_http"] = rc, body.strip()
if __CHECK_TUNNEL_SERVICE__:
    out["relay_active"] = run(["systemctl", "is-active", "ts-relay-tunnel.service"])[1]
    out["relay_enabled"] = run(["systemctl", "is-enabled", "ts-relay-tunnel.service"])[1]
print(json.dumps(out))
'''


def build_remote_script(expected_socks5: str, check_tunnel_service: bool) -> str:
    return REMOTE_SCRIPT.replace("__LOCAL_SOCKS5__", expected_socks5).replace(
        "__CHECK_TUNNEL_SERVICE__", "True" if check_tunnel_service else "False"
    )


def ssh_command(target: str, use_jump: bool, jump: str, timeout: int, host_key_alias: str = "") -> list[str]:
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={timeout}"]
    if use_jump and jump:
        cmd += ["-J", jump]
    if host_key_alias:
        cmd += ["-o", f"HostKeyAlias={host_key_alias}"]
    cmd.append(target)
    return cmd


def evaluate_host(name: str, meta: dict, raw: dict | None, error: str) -> dict:
    problems: list[str] = []
    if raw is None:
        return {"host": name, "ok": False, "problems": [f"ssh/remote-collect-failed: {error}"], "detail": {}}
    if raw.get("ts_active") != "active":
        problems.append(f"tailscaled is-active={raw.get('ts_active')}")
    env = raw.get("ts_env") or ""
    exp = meta["expected_all_proxy"]
    if exp not in env:
        problems.append(f"ALL_PROXY mismatch (expect {exp})")
    if "fshwjw.top" not in env or "82.156.154.76" not in env:
        problems.append("NO_PROXY missing self-built DERP direct exclusion (fshwjw.top / 82.156.154.76)")
    try:
        st = json.loads(raw.get("tailscale_status_json") or "{}")
        backend = st.get("BackendState")
        health = st.get("Health") or []
    except ValueError:
        backend, health = "invalid-json", ["status-json-parse-failed"]
    if backend != "Running":
        problems.append(f"BackendState={backend}")
    if health:
        problems.append(f"Health={health}")
    if raw.get("socks5_http") != "200":
        problems.append(f"socks5 controlplane http={raw.get('socks5_http')} (rc={raw.get('socks5_http_rc')})")
    if meta["check_tunnel_service"]:
        if raw.get("relay_active") != "active":
            problems.append(f"ts-relay-tunnel is-active={raw.get('relay_active')}")
        if raw.get("relay_enabled") != "enabled":
            problems.append(f"ts-relay-tunnel is-enabled={raw.get('relay_enabled')}")
        listen = raw.get("ss_listen") or ""
        for bind_ip in ("127.0.0.1:11080", "192.168.77.31:11080"):
            if bind_ip not in listen:
                problems.append(f"missing listen {bind_ip}")
    detail = {
        "tailscale_active": raw.get("ts_active"),
        "backend_state": backend,
        "health": health,
        "socks5_http": raw.get("socks5_http"),
        "relay_active": raw.get("relay_active"),
    }
    return {"host": name, "ok": not problems, "problems": problems, "detail": detail}


def check_one(name: str, meta: dict, jump: str, timeout: int) -> dict:
    script = build_remote_script(meta["local_socks5"], meta["check_tunnel_service"])
    cmd = ssh_command(meta["ssh_target"], meta["use_jump"], jump, timeout, meta.get("host_key_alias", ""))
    cmd += ["sudo -n python3 -" if meta["ssh_target"].startswith("ops@") else "python3 -"]
    try:
        r = subprocess.run(cmd, input=script.encode("utf-8"), capture_output=True, timeout=timeout * 3 + 20)
        if r.returncode != 0:
            return evaluate_host(name, meta, None, f"ssh rc={r.returncode}: {r.stderr.decode('utf-8', 'ignore').strip()[-200:]}")
        return evaluate_host(name, meta, json.loads(r.stdout.decode("utf-8")), "")
    except Exception as exc:
        return evaluate_host(name, meta, None, f"{type(exc).__name__}: {exc}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="只读巡检控制面 SOCKS5 中转链路与相关 tailscaled（不改任何配置）")
    ap.add_argument("--jump", default="xiamingxing@100.124.50.75", help="LAN SSH 跳板（空串禁用）")
    ap.add_argument("--timeout", type=int, default=10, help="单次 SSH 连接超时秒数")
    ap.add_argument("--only", default="", help="只检查指定主机名")
    ap.add_argument("--json", action="store_true", help="输出 JSON 报告")
    ap.add_argument("--quiet", action="store_true", help="全部正常时不输出（失败仍输出）")
    ap.add_argument("--state-file", default="", help="可选：将报告 JSON 原子写入指定本地状态文件")
    ap.add_argument("--no-lock", action="store_true", help="不加文件锁（默认加锁防重叠）")
    args = ap.parse_args(argv)

    lock_fh = None
    if not args.no_lock:
        DEFAULT_STATE_DIR.mkdir(parents=True, exist_ok=True)
        lock_fh = open(DEFAULT_STATE_DIR / "ts-socks5-check.lock", "w")
        try:
            fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if not args.json and not args.quiet:
                print("another check holds lock; skip")
            return 0

    try:
        items = [(n, m) for n, m in HOSTS.items() if not args.only or args.only in n]
        with ThreadPoolExecutor(max_workers=max(1, len(items))) as ex:
            results = list(ex.map(lambda kv: check_one(kv[0], kv[1], args.jump, args.timeout), items))
        ok = all(r["ok"] for r in results)
        report = {"ts": time.time(), "ok": ok, "results": results}
        if args.state_file:
            sf = Path(args.state_file)
            sf.parent.mkdir(parents=True, exist_ok=True)
            tmp = sf.with_suffix(sf.suffix + ".tmp")
            tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            tmp.replace(sf)
        if args.json:
            if not args.quiet or not ok:
                print(json.dumps(report, ensure_ascii=False, indent=2))
        elif not ok or not args.quiet:
            for r in results:
                status = "OK  " if r["ok"] else "FAIL"
                line = f"{status} {r['host']:16s} socks5_http={r['detail'].get('socks5_http')} backend={r['detail'].get('backend_state')}"
                if r["problems"]:
                    line += " | " + "; ".join(r["problems"])
                print(line)
            print(f"TOTAL={len(results)} OK={sum(1 for r in results if r['ok'])} FAIL={sum(1 for r in results if not r['ok'])}")
        return 0 if ok else 1
    finally:
        if lock_fh is not None:
            lock_fh.close()


if __name__ == "__main__":
    sys.exit(main())
