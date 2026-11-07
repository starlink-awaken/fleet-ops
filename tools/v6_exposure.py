#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""IPv6 入站暴露检查:从外部探测点连家里机器的全局 v6 地址,发现任何开放端口就告警。

  v6_exposure.py [--notify]           读 state.json 里的 v6_addr 逐台检查
  v6_exposure.py --addr studio-01=ADDR  手工指定地址(state.json 里没有时)

退出码:1=EXPOSED,2=UNKNOWN,0=完整覆盖且 CLOSED。
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import re
import subprocess
import sys
import time

import notify
from fleetlib import CONFIG, load_inventory, load_toml, state_dir
from collect import ssh_name_resolves

# 探测点需有 python3。只连接、不发送数据;仅明确拒绝连接表示 closed。
# 超时、无路由、资源/工具错误均为 unknown,不能当成防火墙已经关闭端口。
SCRIPT = r"""
import errno
import socket
import sys
from concurrent.futures import ThreadPoolExecutor

addr = sys.argv[1]
ports = [int(p) for p in sys.argv[2:]]

def check(port):
    status = "unknown"
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as sock:
            sock.settimeout(4)
            sock.connect((addr, port))
            status = "open"
    except OSError as exc:
        if exc.errno == errno.ECONNREFUSED:
            status = "closed"
    return f"{port}={status}"

with ThreadPoolExecutor(max_workers=min(32, len(ports))) as pool:
    for line in pool.map(check, ports):
        print(line, flush=True)
"""
RESPONSE_RE = re.compile(r"([1-9][0-9]{0,4})=(open|closed|unknown)")


def merge_port_status(by_vantage: dict[str, dict[str, str]], ports: list[int]) -> dict[str, str]:
    """多探测点证据合成: 任一 open 即 open; 全员一致 closed 才 closed; 否则 unknown(不猜)。"""
    merged = {}
    for p in ports:
        observations = [r[str(p)] for r in by_vantage.values()]
        merged[str(p)] = ("open" if "open" in observations else
                          "closed" if observations and all(s == "closed" for s in observations)
                          else "unknown")
    return merged


def validate_ports(ports: list[int]) -> None:
    if (not isinstance(ports, list) or not ports
            or any(type(p) is not int or not 1 <= p <= 65535 for p in ports)
            or len(set(ports)) != len(ports)):
        raise ValueError("端口必须是非空、不重复的 1..65535 整数列表")


def probe(vantage: str, addr: str, ports: list[int]) -> dict[int, str] | None:
    try:
        # IPv6Address 接受 scope ID,但跨机器探测不接受接口相关的地址。
        if not isinstance(addr, str) or "%" in addr:
            raise ValueError
        ipaddress.IPv6Address(addr)
    except (ValueError, ipaddress.AddressValueError):
        raise ValueError(f"非法 IPv6 字面量: {addr!r}") from None
    validate_ports(ports)
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", vantage, "python3", "-",
           addr, *map(str, ports)]
    timed_out = False
    try:
        r = subprocess.run(cmd, input=SCRIPT, capture_output=True, text=True, timeout=120)
        stdout, malformed = r.stdout, r.returncode != 0
    except subprocess.TimeoutExpired as exc:
        # text=True 时 TimeoutExpired 的部分输出仍可能是 bytes。
        # 超时只保留已完整收到的开放证据,绝不贡献关闭证据。
        stdout, malformed, timed_out = exc.stdout, True, True
    except (OSError, subprocess.SubprocessError):
        return None
    if not isinstance(stdout, (str, bytes)):
        return None
    res: dict[int, str] = {}
    seen: set[int] = set()
    for raw_line in stdout.splitlines(keepends=True):
        try:
            line = raw_line.decode("ascii") if isinstance(raw_line, bytes) else raw_line
        except UnicodeDecodeError:
            malformed = True
            continue
        if timed_out and not line.endswith("\n"):
            continue  # 截断的末行不能作为完整协议记录。
        match = RESPONSE_RE.fullmatch(line.rstrip("\r\n"))
        if match is None or int(match[1]) not in ports:
            malformed = True
            continue
        port, status = int(match[1]), match[2]
        if port in seen:
            malformed = True
        seen.add(port)
        # 开放证据不能被重复行/畸形伴随行覆盖;畸形响应不能提供关闭证据。
        if res.get(port) != "open":
            res[port] = status
    if malformed:
        res = {p: s for p, s in res.items() if s == "open"}
    return res or None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--notify", action="store_true")
    ap.add_argument("--tolerate-unknown", action="store_true",
                    help="DROP 型防火墙下 UNKNOWN 属正常态: rc 按 0 记(调度器用, 避免台账恒 fail)")
    ap.add_argument("--addr", action="append", default=[], metavar="ID=ADDR")
    a = ap.parse_args()

    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    results: dict[str, dict[str, str]] = {}
    coverage: dict[str, dict] = {}
    snapshot = {"ts": time.time(), "vantages": [], "results": results,
                "coverage": coverage, "status": "UNKNOWN"}

    def save() -> None:
        # 同目录原子替换,避免读者看到截断的结果。
        tmp = d / "v6_exposure.json.tmp"
        tmp.write_text(json.dumps(snapshot, indent=2))
        tmp.replace(d / "v6_exposure.json")

    try:
        cfg = load_toml(CONFIG / "exposure.toml")
        ports = cfg["ports"]
        validate_ports(ports)
        required = cfg["vantages"]
        if (not isinstance(required, list) or not required
                or any(not isinstance(v, str) or not v for v in required)
                or len(set(required)) != len(required)):
            raise ValueError("必须配置非空、不重复的探测点列表")
        overrides = dict(x.split("=", 1) for x in a.addr)
    except (OSError, ValueError, KeyError) as exc:
        print(f"UNKNOWN: 配置或 --addr 无效: {exc}", file=sys.stderr)
        save()
        return 2
    try:
        state = json.loads((d / "state.json").read_text())
        hosts = state.get("hosts", {})
        targets = {hid: h["v6_addr"] for hid, h in hosts.items() if h.get("v6_addr")}
    except (OSError, ValueError, AttributeError, TypeError):
        targets = {}
    targets.update(overrides)
    zones = {h["id"]: h["zone"] for h in load_inventory()}
    targets = {k: v for k, v in targets.items() if zones.get(k) in cfg["zones"]}

    vantages = [v for v in required if ssh_name_resolves(v)]
    snapshot["vantages"] = vantages
    snapshot["required_vantages"] = required
    snapshot["ports"] = ports
    if not vantages:
        print("UNKNOWN: 本机 ssh 配置里没有任何探测点别名,无法检查", file=sys.stderr)
    if not targets:
        print("UNKNOWN: 没有可检查的目标(state.json 里没有 v6_addr;先运行 collect.py,或用 --addr)", file=sys.stderr)
        save()
        return 2

    statuses = []
    for hid, addr in sorted(targets.items()):
        by_vantage = {}
        for v in required:
            response = None
            if v in vantages:
                try:
                    response = probe(v, addr, ports)
                except ValueError:
                    pass  # 非法目标地址是未完成的探测,不能解除已有告警。
            by_vantage[v] = {str(p): (response or {}).get(p, "unknown") for p in ports}
        merged = merge_port_status(by_vantage, ports)
        results[hid] = merged
        opened = sorted(int(p) for p, s in merged.items() if s == "open")
        observed = sum(s in ("open", "closed") for r in by_vantage.values() for s in r.values())
        expected = len(required) * len(ports)
        complete = observed == expected
        status = "EXPOSED" if opened else "CLOSED" if complete else "UNKNOWN"
        statuses.append(status)
        coverage[hid] = {"status": status, "complete": complete, "expected": expected,
                         "observed": observed, "vantages": by_vantage}
        detail = "🔴 开放: " + str(opened) if opened else "🛡 全部关闭" if status == "CLOSED" else "UNKNOWN: 探测不完整"
        print(f"{hid:12} {detail}  (有效探测 {observed}/{expected})")
        if opened and a.notify:
            notify.send(hid, "v6-exposed", "crit", f"IPv6 入站端口对公网开放: {opened}")
        elif status == "CLOSED" and a.notify:
            notify.resolve(hid, "v6-exposed")

    snapshot["status"] = "EXPOSED" if "EXPOSED" in statuses else "UNKNOWN" if "UNKNOWN" in statuses else "CLOSED"
    save()
    rc = {"EXPOSED": 1, "UNKNOWN": 2, "CLOSED": 0}[snapshot["status"]]
    # DROP 型防火墙(家宽常态)下 UNKNOWN 结构性不可达, 是"正常态"而非故障:
    # --tolerate-unknown 供调度器(cycle.sh)用, 让 jobs 台账不记恒定 fail; snapshot.status 仍如实。
    if rc == 2 and a.tolerate_unknown:
        print("(tolerate-unknown: DROP 防火墙下 UNKNOWN 属正常态, rc 按 0 记)")
        return 0
    return rc


if __name__ == "__main__":
    sys.exit(main())
