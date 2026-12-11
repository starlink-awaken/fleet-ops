#!/usr/bin/env python3
"""服务启停（安全优先）：按注册表声明的方式操作，白名单 + dry-run + 审计。

## 为什么需要它

用户要求「服务启停」。在此之前，重启一个服务要手工 SSH 到机器上敲命令，
既慢又容易敲错（本轨在 F4 演练时就手工敲了三条）。

## 托管方式有三种，不能一刀切

| manage 值 | 含义 | 启停方式 |
|---|---|---|
| `launchd:<label>` | launchd 托管（LaunchAgent/LaunchDaemon） | `launchctl kickstart/bootout/bootstrap` |
| `watchdog:<name>` | cron watchdog 拉起（中枢三入口） | 需先停 watchdog 才能真停；此处仅报告 |
| `manual` / 未声明 | 人工启动（模型服务等） | **拒绝自动操作**，只报告 |

**设计原则：宁可拒绝，不可误停。** 未在注册表声明 `manage` 的服务一律不走本工具。

## 安全约束

1. **白名单**：只操作注册表里 `manage` 显式声明的服务。
2. **dry-run 默认**：不加 `--yes` 只打印将要执行的命令。
3. **审计**：每次真实操作写 `~/.local/state/fleet-ops/service-ctl-audit.jsonl`。
4. **本地执行**：`--node` 必须是本机，跨机操作请先 SSH 过去（避免本工具变成远程控制面）。

## 用法

    python3 tools/service_ctl.py list                     # 列出可管理的服务
    python3 tools/service_ctl.py status <name>
    python3 tools/service_ctl.py restart <name>           # 默认 dry-run
    python3 tools/service_ctl.py restart <name> --yes     # 真执行
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:
    try:
        import tomli as tomllib  # type: ignore
    except ModuleNotFoundError:
        tomllib = None  # type: ignore

REPO = Path(__file__).resolve().parent.parent
REGISTRY = REPO / "config" / "tailscale-service-registry.toml"
HOSTS = REPO / "inventory" / "hosts.toml"
STATE = Path.home() / ".local" / "state" / "fleet-ops"
AUDIT = STATE / "service-ctl-audit.jsonl"
MAINT = STATE / "maintenance.json"


def load_maintenance() -> dict:
    """维护窗口：{name: {"since": ts, "note": str}}。

    独立状态文件而非写回注册表——注册表是策略源，频繁改写 TOML 容易破坏格式；
    维护是**有期限的运维状态**，放 state 更合适，也更容易回退。
    """
    if not MAINT.exists():
        return {}
    try:
        return json.loads(MAINT.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_maintenance(d: dict) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    MAINT.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")

# 本机身份判定：**优先用 tailnet IPv4 匹配注册表的 address**。
# 原因：四码合一里 OS hostname 可能与 id/access_name 都不同（MBP 的 hostname 是 mbp，
# 而注册表 host=infer-01、address=100.68.80.44），只按名字匹配会全部误拒（2026-12-11 实测）。
def _local_tailnet_ip() -> str | None:
    ts = "/opt/homebrew/bin/tailscale"
    if not os.path.exists(ts):
        return None
    for sock in (os.environ.get("TAILSCALE_SOCKET"),
                 "/var/run/tailscale.brew.sock",
                 "/var/run/tailscaled.socket",
                 None):
        if sock and not os.path.exists(sock):
            continue
        cmd = [ts] + ([f"--socket={sock}"] if sock else []) + ["ip", "-4"]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        except Exception:
            continue
        if p.returncode == 0:
            for line in p.stdout.splitlines():
                if line.strip().startswith("100."):
                    return line.strip()
    return None


def _local_names() -> set[str]:
    names = {os.uname().nodename.split(".")[0]}
    try:
        if tomllib is None:
            return names
        d = tomllib.loads(HOSTS.read_text(encoding="utf-8"))
        host = os.uname().nodename.split(".")[0]
        for h in d.get("host", []):
            ids = {h.get("id"), h.get("access_name"), h.get("tailnet_name")}
            if host in ids:
                names |= {x for x in ids if x}
    except Exception:
        pass
    return names


ME = os.uname().nodename.split(".")[0]
LOCAL_NAMES = _local_names()
LOCAL_IP = _local_tailnet_ip()


def is_local(svc: dict) -> bool:
    """服务是否在本机：tailnet IP 优先（最可靠），退回名字集合。"""
    addr = svc.get("address")
    if addr and LOCAL_IP and addr == LOCAL_IP:
        return True
    return svc.get("host") in LOCAL_NAMES


def load_registry() -> list[dict]:
    if tomllib is None or not REGISTRY.exists():
        return []
    try:
        d = tomllib.loads(REGISTRY.read_text(encoding="utf-8"))
    except Exception:
        return []
    return d.get("service", [])


def find(services: list[dict], name: str) -> dict | None:
    for s in services:
        if s.get("name") == name:
            return s
    return None


def parse_manage(svc: dict) -> tuple[str, str] | None:
    """返回 (kind, target)。未声明或非法一律 None（不操作）。"""
    raw = svc.get("manage")
    if not raw:
        return None
    if ":" not in raw:
        return None
    kind, target = raw.split(":", 1)
    if kind not in ("launchd", "watchdog"):
        return None
    return kind, target


def launchd_state(label: str) -> dict:
    """读 launchctl print 的关键状态。"""
    try:
        p = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{label}"],
                           capture_output=True, text=True, timeout=10)
        if p.returncode != 0:
            p = subprocess.run(["launchctl", "print", f"system/{label}"],
                               capture_output=True, text=True, timeout=10)
        if p.returncode != 0:
            return {"loaded": False}
        txt = p.stdout
        state = pid = None
        for line in txt.splitlines():
            line = line.strip()
            if line.startswith("state ="):
                state = line.split("=", 1)[1].strip()
            elif line.startswith("pid ="):
                pid = line.split("=", 1)[1].strip()
        return {"loaded": True, "state": state, "pid": pid}
    except Exception as exc:
        return {"loaded": False, "error": str(exc)}


def plan(kind: str, target: str, action: str, domain: str = "gui") -> list[list[str]]:
    """构造要执行的 launchctl 命令序列（不执行）。"""
    dom = f"{domain}/{os.getuid()}" if domain == "gui" else "system"
    if kind == "launchd":
        if action == "restart":
            return [["launchctl", "kickstart", "-k", f"{dom}/{target}"]]
        if action == "start":
            return [["launchctl", "kickstart", f"{dom}/{target}"]]
        if action == "stop":
            # 先 bootout 再标记（kickstart 无法停）；恢复用 start + bootstrap
            plist = Path.home() / "Library" / "LaunchAgents" / f"{target}.plist"
            cmds = [["launchctl", "bootout", f"{dom}/{target}"]]
            if plist.exists():
                cmds.append(["launchctl", "bootstrap", dom, str(plist)])
            return cmds
    return []


def audit(rec: dict) -> None:
    try:
        STATE.mkdir(parents=True, exist_ok=True)
        with AUDIT.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": time.time(), **rec}, ensure_ascii=False) + "\n")
    except Exception:
        pass


def main() -> int:
    ap = argparse.ArgumentParser(description="服务启停（白名单 + dry-run）")
    ap.add_argument("action",
                    choices=["list", "status", "start", "stop", "restart", "maintenance"])
    ap.add_argument("name", nargs="?")
    ap.add_argument("state", nargs="?", choices=["on", "off"], help="maintenance 用")
    ap.add_argument("--note", default="", help="维护说明")
    ap.add_argument("--yes", action="store_true", help="真正执行（否则 dry-run）")
    args = ap.parse_args()

    services = load_registry()
    if not services:
        print(f"[FAIL] 无法读取注册表 {REGISTRY}", file=sys.stderr)
        return 2

    # maintenance 独立处理：它是"标注状态"，不需要 manage 声明，也不改注册表
    if args.action == "maintenance":
        if not args.name:
            m = load_maintenance()
            if not m:
                print("  当前无服务处于维护窗口")
            else:
                print(f"=== 维护窗口中的服务（{len(m)}）===")
                for k, v in sorted(m.items()):
                    since = time.strftime("%m-%d %H:%M", time.localtime(v.get("since", 0)))
                    print(f"  {k:26s} since {since}  {v.get('note','')}")
            return 0
        if args.state not in ("on", "off"):
            print("[FAIL] maintenance 需要 on|off", file=sys.stderr)
            return 2
        if not find(services, args.name):
            print(f"[REFUSE] '{args.name}' 不在注册表，不接受维护标注", file=sys.stderr)
            return 2
        m = load_maintenance()
        if args.state == "on":
            m[args.name] = {"since": time.time(), "note": args.note}
            print(f"  已进入维护窗口: {args.name}")
        else:
            m.pop(args.name, None)
            print(f"  已退出维护窗口: {args.name}")
        save_maintenance(m)
        audit({"service": args.name, "action": f"maintenance:{args.state}",
               "note": args.note})
        return 0

    if args.action == "list":
        print(f"=== 可管理服务（本机 {ME}）===")
        print(f"  {'name':<26} {'manage':<34} {'host'}")
        for s in services:
            m = parse_manage(s)
            label = s.get("manage") or "—(不可自动管理)"
            mark = "" if m else "  ← 只读"
            print(f"  {s.get('name',''):<26} {label:<34} {s.get('host','')}{mark}")
        return 0

    if not args.name:
        print("[FAIL] 需要服务名（先用 list 查看）", file=sys.stderr)
        return 2

    svc = find(services, args.name)
    if not svc:
        print(f"[FAIL] 注册表里没有服务 '{args.name}'（未登记的服务不接受启停）", file=sys.stderr)
        return 2

    # 只允许本机操作：跨机启停等于远程控制面，风险与本工具定位不符
    if not is_local(svc):
        print(f"[REFUSE] 该服务在 {svc.get('host')}（address={svc.get('address')}），"
              f"本机 {ME}（tailnet {LOCAL_IP}）。请先 ssh 到目标机再执行本工具。",
              file=sys.stderr)
        return 2

    parsed = parse_manage(svc)
    if not parsed:
        print(f"[REFUSE] 服务 '{args.name}' 未声明 manage（或声明非法），"
              f"按安全原则拒绝自动操作。\n"
              f"         如要托管，请在注册表加 manage = \"launchd:<label>\"。", file=sys.stderr)
        return 2

    kind, target = parsed

    if args.action == "status":
        if kind == "launchd":
            st = launchd_state(target)
            print(f"  {args.name}: launchd {target} -> {st}")
        else:
            print(f"  {args.name}: 托管方式 {kind}:{target}（watchdog 托管的服务无独立状态，"
                  f"请看观察台）")
        return 0

    cmds = plan(kind, target, args.action)
    if not cmds:
        print(f"[REFUSE] {kind}:{target} 不支持 {args.action}", file=sys.stderr)
        return 2

    print(f"=== {'执行' if args.yes else 'DRY-RUN'} {args.action} {args.name} ===")
    for c in cmds:
        print("  $ " + " ".join(c))

    if not args.yes:
        print("\n  （未加 --yes，未执行任何命令）")
        return 0

    ok = True
    for c in cmds:
        try:
            p = subprocess.run(c, capture_output=True, text=True, timeout=30)
            audit({"service": args.name, "manage": f"{kind}:{target}",
                   "action": args.action, "cmd": c, "rc": p.returncode,
                   "stderr": p.stderr.strip()[:200]})
            print(f"  rc={p.returncode}  {' '.join(c)}")
            if p.returncode != 0:
                ok = False
                if p.stderr.strip():
                    print(f"    stderr: {p.stderr.strip()[:200]}")
        except Exception as exc:
            ok = False
            audit({"service": args.name, "action": args.action, "cmd": c, "error": str(exc)})
            print(f"  ERROR {exc}")
    print(f"\n  审计已写入 {AUDIT}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
