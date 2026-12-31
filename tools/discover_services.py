#!/usr/bin/env python3
"""服务发现（本地）：枚举本机所有监听端口与服务归属，输出结构化 JSON。

## 为什么需要它

注册表（config/tailscale-service-registry.toml）是**人工登记**的，目前只有 22 项；
而实际在跑的监听远多于此（单台 unit-mac-03 就有 11 个）。人工登记必然滞后，
结果就是"某个服务挂了没人知道"——这是用户提出的核心痛点。

本脚本做**发现**：以事实为准（谁在监听），而不是以登记为准。
发现的输出用于与注册表对账，暴露"在跑但未登记"和"已登记但未监听"两个方向。

## 判定口径

- 只认 TCP LISTEN；
- 排除回环以外的不可控来源？——不排除，全部记录，但标注 bind 类型；
- bind 分类：loopback（127.0.0.1/::1）/ tailnet（100.x）/ lan（192.168/10.x）/ wildcard（*）/ other。

## 用法

    python3 tools/discover_services.py            # 人类可读
    python3 tools/discover_services.py --json     # 机器可读（供中枢聚合）

在远端节点执行后回收 JSON，即可在中枢聚合出全舰队视图。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import time

# 2026-12-22 §0.91 同源: 不再硬编码 /opt/homebrew/bin/tailscale。CLI 在 Homebrew
#   但换机/容器里该路径可能不存在; socket 也因机而异(中枢是 brew sock, 传统默认
#   /var/run/tailscaled.socket)。统一走 tailscale_runtime 解析, 并保留原候选兜底。
try:  # 同目录导入(tools/ 作为脚本目录时)
    from tailscale_runtime import resolve_tailscale_bin as _resolve_ts_bin, resolve_tailscale_socket as _resolve_ts_socket  # type: ignore[import-not-found]
except ModuleNotFoundError:
    try:
        from tools.tailscale_runtime import resolve_tailscale_bin as _resolve_ts_bin, resolve_tailscale_socket as _resolve_ts_socket  # type: ignore[import-not-found]
    except ModuleNotFoundError:
        def _resolve_ts_bin() -> str | None:  # type: ignore[misc]
            return None

        def _resolve_ts_socket() -> str | None:  # type: ignore[misc]
            return None

KNOWN_SERVICES = {
    # 进程名关键字 -> 服务名（可扩展；未命中则用进程名）
    "python": "python",
    "python3": "python",
    "node": "node",
    "ollama": "ollama",
    "llama-server": "llama-server",
    "LM Studio": "lm-studio",
    "postgres": "postgres",
    "redis": "redis",
    "nginx": "nginx",
    "coredns": "coredns",
    "hawkui": "hawkui",
}


def _sock_family(addr: str) -> str:
    a = addr.strip()
    if a.startswith("["):
        return "ipv6"
    return "ipv4"


def bind_kind(addr: str) -> str:
    a = addr.replace("[", "").replace("]", "")
    host = a.rsplit(":", 1)[0] if ":" in a else a
    if host in ("127.0.0.1", "::1", "localhost"):
        return "loopback"
    if host.startswith("100."):
        return "tailnet"
    if host.startswith(("192.168.", "10.", "172.16.", "172.17.", "172.18.", "172.19.",
                        "172.2", "172.3")):
        return "lan"
    if host in ("*", "0.0.0.0", "::", ""):
        return "wildcard"
    if host.startswith("fd7a:"):
        return "tailnet6"
    return "other"


def service_name(proc: str) -> str:
    p = proc.strip()
    for key, name in KNOWN_SERVICES.items():
        if key.lower() in p.lower():
            return name
    return p or "unknown"


def scan_serve() -> dict[int, str]:
    """读取 tailscale serve 配置：端口 -> proxy 目标。

    这是发现的关键补充：中枢三入口都是**loopback 监听 + serve 转发**，
    只扫 lsof 会漏掉它们（用户的"不感知"很大程度上来自这里）。

    ⚠ 探测必须逐个 socket 试到"真的拿到配置"为止：首个候选若用默认 socket
      连不上，会**不报错地返回空**，早期版本因此在 None 候选上就 return 了空。
    """
    ts = _resolve_ts_bin()
    if not ts or not os.path.exists(ts):
        return {}
    candidates: list[str | None] = [
        os.environ.get("TAILSCALE_SOCKET"),
        _resolve_ts_socket(),
        "/var/run/tailscale.brew.sock",
        "/var/run/tailscaled.socket",
        None,  # CLI 默认
    ]
    for sock in candidates:
        if sock and not os.path.exists(sock):
            continue
        cmd = [ts] + ([f"--socket={sock}"] if sock else []) + ["serve", "status", "--json"]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        except Exception:
            continue
        if proc.returncode != 0 or not proc.stdout.strip():
            continue
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError:
            continue
        found: dict[int, str] = {}
        for key, handlers in (data.get("Web") or {}).items():
            if ":" not in key:
                continue
            try:
                port = int(key.rsplit(":", 1)[1])
            except ValueError:
                continue
            proxy = ((handlers or {}).get("Handlers") or {}).get("/", {}).get("Proxy")
            if proxy:
                found[port] = proxy
        # 拿到非空配置才算命中；为空说明这个 socket 不是我们要找的 daemon
        if found:
            return found
    return {}


def _resolve_tool(name: str, extra_dirs: tuple = ("/usr/sbin", "/usr/bin", "/sbin", "/bin")) -> str | None:
    import shutil
    found = shutil.which(name)
    if found:
        return found
    for d in extra_dirs:
        p = os.path.join(d, name)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def _scan_lsof() -> list[dict] | None:
    """lsof 枚举。lsof 不存在时返回 None，交由调用方回退。"""
    lsof_bin = _resolve_tool("lsof")
    if not lsof_bin:
        return None
    try:
        out = subprocess.run(
            [lsof_bin, "-nP", "-iTCP", "-sTCP:LISTEN", "-F", "pcn"],
            capture_output=True, text=True, timeout=25,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None

    # -F pcn 输出格式：p<pid>\nc<command>\nn<name>
    entries = []
    pid = cmd = None
    for line in out.splitlines():
        if not line:
            continue
        tag, val = line[0], line[1:]
        if tag == "p":
            pid = val
            cmd = None
        elif tag == "c":
            cmd = val
        elif tag == "n":
            name = val
            if ":" not in name:
                continue
            host, port = name.rsplit(":", 1)
            try:
                port_i = int(port)
            except ValueError:
                continue
            entries.append({
                "pid": int(pid) if pid and pid.isdigit() else None,
                "process": cmd or "?",
                "service": service_name(cmd or ""),
                "bind": host,
                "port": port_i,
                "bind_kind": bind_kind(name),
            })
    return entries


def _scan_ss() -> list[dict] | None:
    """`ss -Htlnp` 回退。

    大量 Linux 主机（实测 unit-bot-01..08）没装 lsof；此前直接判"扫描失败"，
    于是一整批机器在服务发现里是隐形的。ss 是 iproute2 自带，覆盖率远高于 lsof。
    输出形如:
      LISTEN 0 128 0.0.0.0:22 0.0.0.0:* users:(("sshd",pid=1234,fd=3))
    """
    try:
        ss_bin = _resolve_tool("ss")
        if not ss_bin:
            return None
        out = subprocess.run([ss_bin, "-Htlnp"], capture_output=True, text=True, timeout=25).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    entries: list[dict] = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        local, proc = parts[3], parts[-1]
        if ":" not in local:
            continue
        host, port = local.rsplit(":", 1)
        if not port.isdigit():
            continue
        m = re.search(r'users:\(\("([^"]+)",pid=(\d+)', proc)
        name = m.group(1) if m else "?"
        pid = int(m.group(2)) if m else None
        entries.append({
            "pid": pid,
            "process": name,
            "service": service_name(name),
            "bind": host.strip("[]"),
            "port": int(port),
            "bind_kind": bind_kind(local),
        })
    return entries


def scan() -> dict:
    """枚举 TCP LISTEN，解析进程与地址。lsof 优先，缺失时回退 ss。"""
    entries = _scan_lsof()
    via = "lsof"
    if entries is None:
        entries = _scan_ss()
        via = "ss"
        if entries is None:
            return {"ok": False, "error": "lsof/ss 均不可用", "services": []}

    # 合并同 (service, port) 的多 PID（lsof 会为每个 worker 列一行）
    merged: dict[tuple[str, int, str], dict] = {}
    for e in entries:
        key = (e["service"], e["port"], e["bind_kind"])
        if key in merged:
            merged[key]["pids"].append(e["pid"])
            merged[key]["bind"] = e["bind"]  # 保留最后一个
        else:
            merged[key] = {**e, "pids": [e["pid"]]}

    services = sorted(merged.values(), key=lambda x: (x["port"], x["service"]))
    for s in services:
        s["pids"] = sorted({p for p in s["pids"] if p})
        s.pop("pid", None)

    # 标注哪些端口由 serve 暴露（loopback 监听 + tailscaled 转发）
    serve_map = scan_serve()
    for s in services:
        if s["port"] in serve_map:
            s["exposed_via"] = "serve"
            s["serve_target"] = serve_map[s["port"]]
        elif s["bind_kind"] in ("tailnet", "tailnet6", "wildcard", "lan"):
            s["exposed_via"] = "native"
        else:
            s["exposed_via"] = None

    # serve 有配置但本机没监听 —— 这是"已登记/已配置但服务没跑"的强信号
    listening_ports = {s["port"] for s in services}
    serve_without_listener = sorted(p for p in serve_map if p not in listening_ports)

    return {
        "ok": True,
        "host": socket.gethostname().split(".")[0],
        "scan_via": via,  # lsof 或 ss —— 让采集方式可见，避免"扫到了但少一半"无从判断
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "count": len(services),
        "by_kind": _count_by(services, "bind_kind"),
        "by_service": _count_by(services, "service"),
        "by_exposure": _count_by([s for s in services if s.get("exposed_via")], "exposed_via"),
        "serve_configured": len(serve_map),
        "serve_without_listener": serve_without_listener,
        "services": services,
    }


def _count_by(items: list[dict], field: str) -> dict:
    acc: dict[str, int] = {}
    for it in items:
        acc[it[field]] = acc.get(it[field], 0) + 1
    return dict(sorted(acc.items(), key=lambda kv: -kv[1]))


def main() -> int:
    ap = argparse.ArgumentParser(description="本机服务发现")
    ap.add_argument("--json", action="store_true", help="机器可读输出")
    ap.add_argument("--exposed-only", action="store_true",
                    help="只看已暴露的（native 或 serve）")
    args = ap.parse_args()

    res = scan()
    if not res.get("ok"):
        print(f"[FAIL] {res.get('error')}", file=sys.stderr)
        return 2

    if args.exposed_only:
        res["services"] = [s for s in res["services"] if s.get("exposed_via")]
        res["count"] = len(res["services"])

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    print(f"=== {res['host']} 服务发现（{res['count']} 项）===")
    print(f"  按 bind   : {res['by_kind']}")
    print(f"  按暴露方式: {res.get('by_exposure')}  (serve 配置 {res.get('serve_configured')} 条)")
    if res.get("serve_without_listener"):
        print(f"  ⚠ serve 有配置但本机无监听: {res['serve_without_listener']}")
    print()
    print(f"  {'端口':>6}  {'暴露':<7} {'bind':<16} {'服务':<16} {'进程'}")
    for s in res["services"]:
        exp = s.get("exposed_via") or "-"
        print(f"  {s['port']:>6}  {exp:<7} {s['bind']:<16} {s['service']:<16} {s['process']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
