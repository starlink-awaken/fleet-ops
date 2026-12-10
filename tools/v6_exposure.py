#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""IPv6 入站暴露检查:从外部探测点连家里机器的全局 v6 地址,发现任何开放端口就告警。

  v6_exposure.py [--notify]           读 state.json 里的 v6_addr 逐台检查
  v6_exposure.py --addr studio-01=ADDR  手工指定地址(state.json 里没有时)
  v6_exposure.py --fixed-vantages-dir DIR  调度器使用固定身份、固定命令

退出码:1=EXPOSED,2=UNKNOWN,0=完整覆盖且 CLOSED。
"""
from __future__ import annotations

import argparse
import ipaddress
import json
from pathlib import Path
import re
import subprocess
import sys
import time

import notify
import v6_fixed_transport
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
    return parse_probe_response(stdout, ports, malformed=malformed, timed_out=timed_out)


def parse_probe_response(stdout, ports, *, malformed=False, timed_out=False) -> dict[int, str] | None:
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


def fixed_input(path: Path, now: float, zones: dict[str, str], allowed_zones: list[str]
                ) -> tuple[dict[str, str | None], str]:
    """只使用调度器全量快照中本轮获证的两台核定资产。"""
    try:
        state = json.loads(path.read_text())
    except (OSError, ValueError):
        state = {}
    if not isinstance(state, dict):
        state = {}
    stamp = state.get("ts")
    hosts = state.get("hosts")
    targets: dict[str, str | None] = dict.fromkeys(v6_fixed_transport.ASSETS)
    if (state.get("collector") != "unit-mac-03" or type(stamp) not in (int, float)
            or not now - 900 <= stamp <= now + 30 or "selected_host_ids" in state
            or not isinstance(hosts, dict)):
        return targets, "snapshot-unavailable"

    # --only 会把上一轮的资产并回新顶层快照。即使顶层时间是新值，
    # 也要求每台实际观测时间和采集身份都与本轮一致。
    for asset in targets:
        row = hosts.get(asset)
        if zones.get(asset) not in allowed_zones or not isinstance(row, dict):
            continue
        source = row.get("observation_source")
        address = row.get("v6_addr")
        if (row.get("state") == "up" and row.get("observation_result") == "success"
                and row.get("observed_at") == stamp and isinstance(source, dict)
                and source.get("collector") == state["collector"] and isinstance(address, str) and address):
            targets[asset] = address
    return targets, "snapshot-ready"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--notify", action="store_true")
    ap.add_argument("--tolerate-unknown", action="store_true",
                    help="DROP 型防火墙下 UNKNOWN 属正常态: rc 按 0 记(调度器用, 避免台账恒 fail)")
    ap.add_argument("--addr", action="append", default=[], metavar="ID=ADDR")
    ap.add_argument("--fixed-vantages-dir", type=Path, metavar="DIR",
                    help="固定 SSH 信任目录（与 --addr 互斥）")
    a = ap.parse_args()
    fixed_directory = a.fixed_vantages_dir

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
        allowed_zones = cfg["zones"]
        validate_ports(ports)
        required = cfg["vantages"]
        if (not isinstance(required, list) or not required
                or any(not isinstance(v, str) or not v for v in required)
                or len(set(required)) != len(required)):
            raise ValueError("必须配置非空、不重复的探测点列表")
        if fixed_directory is not None and (
            a.addr or set(required) != set(v6_fixed_transport.PROFILES) or tuple(ports) != v6_fixed_transport.PORTS
        ):
            raise ValueError("固定探测模式要求核定探测点与端口，且不接受 --addr")
        overrides = dict(x.split("=", 1) for x in a.addr)
    except (OSError, ValueError, KeyError) as exc:
        print(f"UNKNOWN: 配置或 --addr 无效: {exc}", file=sys.stderr)
        save()
        return 2
    snapshot["required_vantages"] = required
    snapshot["ports"] = ports
    zones = {h["id"]: h["zone"] for h in load_inventory()}
    if fixed_directory is None:
        try:
            state = json.loads((d / "state.json").read_text())
            hosts = state.get("hosts", {})
            targets = {hid: h["v6_addr"] for hid, h in hosts.items() if h.get("v6_addr")}
        except (OSError, ValueError, AttributeError, TypeError):
            targets = {}
        targets.update(overrides)
        targets = {k: v for k, v in targets.items() if zones.get(k) in allowed_zones}
        vantages = [v for v in required if ssh_name_resolves(v)]
    else:
        targets, input_status = fixed_input(d / "state.json", snapshot["ts"], zones, allowed_zones)
        vantages = required
        snapshot["transport"] = "fixed-ssh-v1"
        snapshot["input_status"] = input_status
        if input_status == "snapshot-unavailable":
            print("UNKNOWN: 缺少可信的 M4 当前全量采集快照", file=sys.stderr)
    snapshot["vantages"] = vantages
    if not vantages:
        print("UNKNOWN: 本机 ssh 配置里没有任何探测点别名,无法检查", file=sys.stderr)
    if not targets:
        print("UNKNOWN: 没有可检查的目标(state.json 里没有 v6_addr;先运行 collect.py,或用 --addr)", file=sys.stderr)
        save()
        return 2

    statuses = []
    for hid, addr in sorted(targets.items()):
        by_vantage = {}
        diagnostics = {}
        for v in required:
            response = None
            if fixed_directory is not None:
                if addr is None:
                    diagnostics[v] = ("snapshot-unavailable" if input_status == "snapshot-unavailable"
                                      else "asset-sample-unavailable")
                else:
                    stdout, diagnosis = v6_fixed_transport.probe(fixed_directory, v, hid, addr)
                    response = parse_probe_response(stdout, ports, malformed=diagnosis != "reply",
                                                    timed_out=diagnosis in ("timeout", "invalid-reply"))
                    diagnostics[v] = diagnosis if response is not None or diagnosis != "reply" else "invalid-reply"
            elif v in vantages:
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
        if fixed_directory is not None:
            coverage[hid]["transport_diagnostics"] = diagnostics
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
    if rc == 2 and a.tolerate_unknown and snapshot.get("input_status") != "snapshot-unavailable":
        print("(tolerate-unknown: DROP 防火墙下 UNKNOWN 属正常态, rc 按 0 记)")
        return 0
    return rc


if __name__ == "__main__":
    sys.exit(main())
