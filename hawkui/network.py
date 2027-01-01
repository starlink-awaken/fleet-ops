"""网络设施层 —— 采集中枢现场的网段/网关/邻居发现(只读), 与机器清单交叉核对。

为什么这层是动态的, 而不是写进机器清单:
  路由器/交换机/AP 是"会动"的东西 —— 换 IP、增减、换代, 而机器清单是有版本的台账。
  实测 2026-12-04: 文档 NETWORK-ARCHITECTURE.md 里的 Tenda 管理交换机 192.168.77.102
  已既不 ping 也不开任何端口(文档过期), 而现场另有若干台清单外的设备在跑。
  ⇒ 网络层取**现场事实**, 机器层取**清单**, 两者交叉核对后并列呈现:
    - 已登记邻居 → 直接对上机器 id
    - 未登记邻居 → 显式标"待确认", 而不是悄悄消失
    - 网关       → 由默认路由判定(不是猜)
    - 管理型设备 → 由"开着管理口"(22/23/80/443/8080/8291/37215/8443)判定

现场事实的四个来源(互相交叉验证, 都不是猜):
  1. ifconfig / netstat  → 本机网段与默认路由 ⇒ 网关权威判据
  2. arp -an             → 二层邻居(有 MAC 的才算数, 广播/组播/未解析丢弃)
  3. ping 单包探测       → 存活与否(ARP 表会留过期条目, 不 ping 就是在撒谎)
  4. nc 管理口探测       → 是不是"有管理面"的设备(路由器/交换机/AP/NAS)

只读保证: 只跑 ifconfig / arp -an / netstat -rn / ping / nc —— 全是读操作, 不写任何状态,
          不改路由、不发配置、不触碰采集状态文件。
"""
from __future__ import annotations

import asyncio
import ipaddress
import re
import shlex
import time
import tomllib
from pathlib import Path

CACHE_TTL_SECONDS = 120
SWEEP_INTERVAL_SECONDS = 1800
SSH_TIMEOUT_SECONDS = 40
PROBE_PORTS = (22, 23, 80, 443, 8080, 8291, 37215, 8443)
# 机器清单与网络设施清单同文件(inventory/hosts.toml), 不同表
INVENTORY_PATH = Path.home() / "Project/fleet-ops/inventory/hosts.toml"
MAX_PROBE_TARGETS = 12
MAX_CANDIDATES = 256
SWEEP_LIMIT = 254
PING_BATCH = 48
PING_WAIT_MS = 800

# arp -an: "? (192.168.77.1) at ec:6c:9f:ee:c6:84 on en0 ifscope [ethernet]"
# 注意 macOS 会把 MAC 里前导零省掉(c8:a3:62:9:9d:ad 实为 c8:a3:62:09:9d:ad) ⇒ 归一化在 _normalize_mac。
_ARP_RE = re.compile(r"\((\d{1,3}(?:\.\d{1,3}){3})\)\s+at\s+([0-9a-fA-F:]{5,17})(?:\s+on\s+(\S+))?")
# ifconfig: "\tinet 192.168.77.203 netmask 0xffffff00 broadcast 192.168.77.255"
_INET_RE = re.compile(r"inet\s+(\d{1,3}(?:\.\d{1,3}){3})\s+netmask\s+(0x[0-9a-fA-F]+|\d+\.\d+\.\d+\.\d+)")
_IFACE_NAME_RE = re.compile(r"^([a-z0-9]+):\s+flags=")

_cache: dict = {"at": 0.0, "data": None}
_candidates: set[str] = set()
_sweep: dict = {"at": 0.0}


def _ipv4(value: str) -> str | None:
    try:
        return str(ipaddress.IPv4Address(value))
    except (ipaddress.AddressValueError, ValueError):
        return None


def _ip_key(ip: str) -> tuple:
    try:
        return tuple(int(p) for p in ip.split("."))
    except ValueError:
        return (999, 999, 999, 999)


def _netmask_to_prefix(mask: str) -> int | None:
    """netmask → 前缀长度。十六进制(0xffffff00)与点分(255.255.255.0)都认。

    旧实现用 ipaddress.IPv4Network("0.0.0.0/0xffffff00"), 而 ipaddress 只接受十进制前缀,
    十六进制掩码一律解析失败 ⇒ 网段退化成裸 IP。改为先转成 32 位整数再数连续 1。
    """
    try:
        if mask.startswith("0x"):
            value = int(mask, 16)
        else:
            value = int(ipaddress.IPv4Address(mask))
    except (ValueError, ipaddress.AddressValueError):
        return None
    if value == 0:
        return 0
    if value > 0xFFFFFFFF:
        return None
    bits = format(value, "032b")
    if "01" in bits:           # 非连续掩码 ⇒ 不是合法网段
        return None
    return bits.count("1")


def _normalize_mac(raw: str) -> str | None:
    """MAC 归一化: 补前导零到 6 段; 广播/组播返回 None(不是设备)。"""
    parts = raw.split(":")
    if len(parts) != 6:
        return None
    out = []
    for part in parts:
        if not part or len(part) > 2 or not re.fullmatch(r"[0-9a-fA-F]{1,2}", part):
            return None
        out.append(part.lower().zfill(2))
    mac = ":".join(out)
    if mac == "ff:ff:ff:ff:ff:ff":
        return None
    if int(mac[:2], 16) & 1:   # 组播位
        return None
    return mac


def _usable_ip(ip: str) -> bool:
    """能进拓扑的地址: 排除回环/链路本地/组播/未指定/全 1 广播。"""
    try:
        addr = ipaddress.IPv4Address(ip)
    except (ipaddress.AddressValueError, ValueError):
        return False
    if addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_unspecified:
        return False
    return int(addr) != 0xFFFFFFFF


def parse_ifconfig(text: str) -> list[dict]:
    """ifconfig → [{iface, ip, cidr, prefix}]。只看 IPv4; 掩码十六进制/点分都认。"""
    out: list[dict] = []
    iface = ""
    for line in text.splitlines():
        m = _IFACE_NAME_RE.match(line)
        if m:
            iface = m.group(1)
            continue
        m = _INET_RE.search(line)
        if not m:
            continue
        ip = _ipv4(m.group(1))
        if not ip:
            continue
        prefix = _netmask_to_prefix(m.group(2))
        cidr = f"{ip}/{prefix}" if prefix is not None else ip
        out.append({"iface": iface, "ip": ip, "cidr": cidr, "prefix": prefix})
    return out


def parse_arp(text: str) -> list[dict]:
    """arp -an → [{ip, mac, iface}]。'(incomplete)' / 广播 / 组播 / 链路本地直接丢掉。"""
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for line in text.splitlines():
        m = _ARP_RE.search(line)
        if not m:
            continue
        ip = _ipv4(m.group(1))
        if not ip or not _usable_ip(ip):
            continue
        mac = _normalize_mac(m.group(2))
        if not mac:
            continue
        key = (ip, m.group(3) or "")
        if key in seen:
            continue
        seen.add(key)
        out.append({"ip": ip, "mac": mac, "iface": m.group(3) or ""})
    return out


def parse_routes(text: str) -> list[dict]:
    """netstat -rn -f inet → [{dest, gateway, iface, flags}]。只取网关列是 IP 的行。

    列布局: Destination | Gateway | Flags | Netif | Expire。
    旧实现要求 >=5 列且把最后一列当网卡 —— 而 "default ... en0" 只有 4 列(Expire 常为空),
    于是所有默认路由被丢弃, 网关判据整体失效。
    """
    out: list[dict] = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith(("Destination", "Routing tables", "Internet:")):
            continue
        parts = s.split()
        if len(parts) < 4:
            continue
        dest, gateway, flags = parts[0], parts[1], parts[2]
        gw = _ipv4(gateway)
        if gw is None:
            continue
        iface = parts[3]
        if not re.search(r"\d", iface) and len(parts) >= 5:
            iface = parts[4]       # Flags/Netif 偶尔并成一列
        out.append({"dest": dest, "gateway": gw, "iface": iface, "flags": flags})
    return out


def default_gateways(routes: list[dict]) -> list[dict]:
    """默认路由的网关 = 该网段的出口设备(权威判据, 不靠猜)。"""
    seen: set[tuple[str, str]] = set()
    out: list[dict] = []
    for r in routes:
        if r["dest"] != "default":
            continue
        key = (r["gateway"], r["iface"])
        if key in seen:
            continue
        seen.add(key)
        out.append({"ip": r["gateway"], "iface": r["iface"]})
    return out


def site_segments(segments: list[dict], gateways: list[dict]) -> list[dict]:
    """只保留"现场站点网段": 私有网段(<= /30)或有默认路由的网卡。

    lo0(回环)/ en5(169.254 链路本地)/ utun(Tailscale 隧道)都不是站点网段。
    """
    gw_ifaces = {g["iface"] for g in gateways}
    out: list[dict] = []
    for s in segments:
        if not _usable_ip(s["ip"]):
            continue
        prefix = s.get("prefix")
        net = None
        if prefix is not None:
            try:
                net = ipaddress.ip_network(f"{s['ip']}/{prefix}", strict=False)
            except ValueError:
                net = None
        private = net is not None and net.is_private and net.prefixlen <= 30
        if private or s["iface"] in gw_ifaces:
            out.append(s)
    return out


def inventory_index(inventory: dict) -> dict[str, dict]:
    """清单 → {IP: {id, name, access_name}}(lan_ip / lan_ips / tailnet_ip 都算)。"""
    out: dict[str, dict] = {}
    for hid, inv in (inventory or {}).items():
        ips = []
        for key in ("lan_ip", "tailnet_ip"):
            if inv.get(key):
                ips.append(str(inv[key]))
        ips.extend(str(ip) for ip in (inv.get("lan_ips") or ()))
        for ip in ips:
            out.setdefault(ip, {"id": hid,
                                "name": inv.get("display_name") or inv.get("access_name") or hid,
                                "access_name": inv.get("access_name") or hid})
    return out


def sweep_targets(segments: list[dict], limit: int = SWEEP_LIMIT) -> list[str]:
    """一次全网段扫描的候选地址(只扫 /24 及更小, 大网段不扫)。"""
    out: list[str] = []
    for s in segments:
        prefix = s.get("prefix")
        if prefix is None or prefix > 24:
            continue
        try:
            net = ipaddress.ip_network(f"{s['ip']}/{prefix}", strict=False)
        except ValueError:
            continue
        for host in net.hosts():
            if str(host) != s["ip"]:
                out.append(str(host))
            if len(out) >= limit * max(1, len(segments)):
                break
    return out


def load_facilities(path=None) -> list[dict]:
    """读 inventory/hosts.toml 的 [[facility]] 表 —— 网络设施清单(路由器/交换机/AP/随身WiFi)。

    与 [[host]] 同文件、不同表: 机器清单是有版本的资产台账, 采集器按它取样; 网络设施
    DHCP 会漂、换代、临时插拔, 混进机器清单会让台账天天过期, 也会让采集器去"采集"
    根本不是机器的设备。关系: 现场发现层与本表交叉核对 —— 表里有现场没有 ⇒ 离线,
    现场有表里没有 ⇒ 待确认(不会被悄悄忽略)。
    """
    p = Path(path) if path else INVENTORY_PATH
    try:
        data = tomllib.loads(p.read_text())
    except (OSError, tomllib.TOMLDecodeError):
        return []
    return [f for f in (data.get("facility") or []) if isinstance(f, dict)]


def facility_index(facilities) -> dict[str, dict]:
    """网络设施清单 → {IP: facility}。"""
    out: dict[str, dict] = {}
    for f in facilities or ():
        if not isinstance(f, dict):
            continue
        for ip in f.get("lan_ips") or ():
            out[str(ip)] = f
    return out


def mac_index(inventory: dict) -> dict[str, dict]:
    """清单 → {wol_mac: {id, name, access_name}}。

    DHCP 地址会漂, MAC 才是设备的稳定身份 —— 现场看到的地址没登记时, 用 MAC 反查
    是不是台账里的某台机器(否则一台已登记机器会被报成"清单外设备")。
    """
    out: dict[str, dict] = {}
    for hid, inv in (inventory or {}).items():
        mac = str(inv.get("wol_mac") or "").strip().lower()
        if not mac:
            continue
        out[mac] = {"id": hid,
                    "name": inv.get("display_name") or inv.get("access_name") or hid,
                    "access_name": inv.get("access_name") or hid}
    return out


def offline_facilities(facilities, devices: list[dict], segments=None) -> list[dict]:
    """清单登记、现场没看见的设施 —— 显式列出, 不假装它不存在。

    离线设施仍要落回它所属网段(按登记地址反查网段) —— 否则"清单里有、现场没有"
    这件事在网段视图里就没了位置, 只剩一张漂着的表。

    登记地址非法(手写错成 "invalid"、或带前导零的 192.168.077.1)时怎么办:
    那不是一个地址 —— 既没法在现场核对, 也没法归属网段 ⇒ 直接忽略,
    不许当成一台设施去计数, 更不许抛异常把整层采集打挂。
    """
    seen = {d["ip"] for d in devices}
    out: list[dict] = []
    for f in facilities or ():
        if not isinstance(f, dict):
            continue
        for raw_ip in (f.get("lan_ips") or ()):
            ip = _ipv4(str(raw_ip).strip())
            if ip is None:
                continue
            if ip in seen:
                continue
            out.append({
                "ip": ip, "mac": "", "iface": "", "kind": "facility_offline",
                "host_id": None, "display_name": f.get("display_name", ""),
                "access_name": f.get("access_name", ""),
                "facility_id": f.get("id"), "facility_kind": f.get("kind"),
                "alive": False, "admin_ports": [], "segment": "",
            })
    if out and segments:
        assign_segments(out, segments)
    return out


def classify(segments: list[dict], neighbors: list[dict], gateways: list[dict],
             inventory: dict, alive: set[str] | None = None,
             facilities=None) -> list[dict]:
    """把现场事实与清单交叉核对 → 设备清单。

    inventory: {host_id: {lan_ip, lan_ips, display_name, access_name, ...}}
    alive:     ping 判定存活的地址集合(缺省视为全部存活)
    返回每个设备: ip / mac / iface / segment / kind / host_id / display_name / alive
    kind: gateway(默认网关) | self(采集中枢自己) | host(清单已登记) | managed(清单外且开管理口)
          | unregistered(清单外, 待确认)
    """
    alive = alive if alive is not None else {n["ip"] for n in neighbors}
    inv = inventory_index(inventory)
    macs = mac_index(inventory)
    fac = facility_index(facilities)
    gw_ips = {g["ip"] for g in gateways}
    self_ips = {s["ip"] for s in segments}
    by_ip: dict[str, dict] = {}
    for n in neighbors:
        by_ip.setdefault(n["ip"], n)
    ips = set(by_ip) | {ip for ip in alive if _usable_ip(ip)}
    devices: list[dict] = []
    for ip in sorted(ips, key=_ip_key):
        n = by_ip.get(ip, {})
        mac = n.get("mac", "")
        # 机器身份: IP 优先, MAC 兜底 —— 地址会漂, MAC 才是稳定身份
        host = inv.get(ip) or macs.get(mac)
        facility = fac.get(ip)
        kind = "unregistered"
        if facility:
            kind = "facility"
        elif ip in gw_ips:
            kind = "gateway"
        elif ip in self_ips:
            kind = "self"
        elif host:
            kind = "host"
        devices.append({
            "ip": ip, "mac": mac, "iface": n.get("iface", ""),
            "kind": kind,
            "host_id": host["id"] if host else None,
            "display_name": (facility.get("display_name") if facility
                             else (host["name"] if host else "")),
            "access_name": (facility.get("access_name") if facility
                            else (host["access_name"] if host else "")),
            "facility_id": facility.get("id") if facility else None,
            "facility_kind": facility.get("kind") if facility else None,
            "alive": ip in alive,
            "admin_ports": [],
        })
    return devices


def assign_segments(devices: list[dict], segments: list[dict]) -> list[dict]:
    """按 IP 归属把设备落到网段(比 ARP 的 iface 字段可靠: ping 命中的没有 iface)。"""
    nets = []
    for s in segments:
        prefix = s.get("prefix")
        if prefix is None:
            continue
        try:
            nets.append((s, ipaddress.ip_network(f"{s['ip']}/{prefix}", strict=False)))
        except ValueError:
            continue
    for d in devices:
        raw = _ipv4(d.get("ip") or "")
        if raw is None:
            # 地址非法 ⇒ 归属未知(显式空), 不许瞎猜一个网段, 也不许抛异常打挂整层
            d["segment"] = ""
            continue
        addr = ipaddress.IPv4Address(raw)
        for s, net in nets:
            if addr in net:
                d["segment"] = s["cidr"]
                d["iface"] = s["iface"]
                break
        else:
            # 落在所有现场网段之外 ⇒ 归属未知。显式写空而不是 setdefault ——
            # 否则调用方预设的旧 segment 会原样留着(看着像有归属, 其实没有)。
            d["segment"] = ""
    return devices


def segment_rows(devices: list[dict], segments: list[dict], gateways: list[dict]) -> list[dict]:
    """网段汇总: 每段一行(网关/邻居数/存活/已登记/管理设备/待确认)。"""
    rows: list[dict] = []
    for s in segments:
        members = [d for d in devices if d.get("segment") == s["cidr"]]
        net_cidr = ""
        if s.get("prefix") is not None:
            try:
                net_cidr = str(ipaddress.ip_network(f"{s['ip']}/{s['prefix']}", strict=False))
            except ValueError:
                net_cidr = ""
        rows.append({
            "iface": s["iface"], "cidr": s["cidr"], "net": net_cidr, "ip": s["ip"],
            "gateway": next((g["ip"] for g in gateways if g["iface"] == s["iface"]), None),
            # neighbors = 现场二层邻居数: 离线设施只是"清单里有、现场没看见",
            # 不是邻居 ⇒ 不许把它算进邻居数(否则网段视图的邻居数会虚高)。
            "neighbors": len([d for d in members if d["kind"] != "facility_offline"]),
            "alive": len([d for d in members if d["alive"]]),
            "hosts": len([d for d in members if d["kind"] in ("host", "self")]),
            "facilities": len([d for d in members if d["kind"] in ("facility", "facility_offline")]),
            "facilities_offline": len([d for d in members if d["kind"] == "facility_offline"]),
            "managed": len([d for d in members if d["kind"] == "managed"]),
            "unregistered": len([d for d in members if d["kind"] == "unregistered"]),
        })
    return rows


def _remote_bundle_cmd() -> str:
    """远端一次取全三段(ifconfig/arp/routes)。只读命令, 用 sh -c 跑。"""
    inner = ("ifconfig 2>/dev/null; echo '###ARP###'; arp -an 2>/dev/null; "
             "echo '###ROUTES###'; netstat -rn -f inet 2>/dev/null")
    return "sh -c " + shlex.quote(inner)


def _remote_ping_cmd(ips: list[str]) -> str:
    """并发 ping(单包, PING_WAIT_MS 毫秒超时), 回显存活 IP。"""
    script = (
        "n=0\n"
        "for ip in \"$@\"; do\n"
        "  (ping -c 1 -W %d \"$ip\" >/dev/null 2>&1 && echo \"$ip\") &\n"
        "  n=$((n+1))\n"
        "  if [ $((n %% %d)) -eq 0 ]; then wait; fi\n"
        "done\n"
        "wait\n"
    ) % (PING_WAIT_MS, PING_BATCH)
    return "sh -c " + shlex.quote(script) + " -- " + " ".join(ips)


def _remote_probe_cmd(ips: list[str]) -> str:
    """远端端口探测: 只对给定 IP 列表, 端口并行、IP 串行, 单次连接 1s 超时。"""
    ports = " ".join(str(p) for p in PROBE_PORTS)
    inner = (
        "for ip in " + " ".join(ips) + "; do "
        "for p in " + ports + "; do "
        "(nc -z -G 1 -w 1 \"$ip\" \"$p\" >/dev/null 2>&1 && echo \"$ip $p\") & "
        "done; wait; "
        "done"
    )
    return "sh -c " + shlex.quote(inner)


async def _ssh_run(hub_alias: str, remote: str, timeout: int = SSH_TIMEOUT_SECONDS) -> str:
    argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
            "--", hub_alias, remote]
    proc = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return ""
    except OSError:
        return ""
    return out.decode("utf-8", "replace")


def _split_bundle(raw: str) -> tuple[str, str, str]:
    parts = raw.split("###ARP###")
    ifconfig_text = parts[0]
    rest = parts[1].split("###ROUTES###") if len(parts) > 1 else ["", ""]
    return ifconfig_text, (rest[0] if rest else ""), (rest[1] if len(rest) > 1 else "")


def _parse_probe(text: str) -> dict[str, list[int]]:
    out: dict[str, list[int]] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        ip, port = _ipv4(parts[0]), parts[1]
        if not ip or not port.isdigit():
            continue
        out.setdefault(ip, []).append(int(port))
    return {ip: sorted(set(ports)) for ip, ports in out.items()}


async def fetch_network(hub_alias: str, inventory: dict, *, force: bool = False,
                        facilities=None) -> dict:
    """采集中枢现场的网络层事实 + 与清单的交叉核对(带缓存)。"""
    now = time.time()
    if not force and _cache["data"] is not None and now - _cache["at"] < CACHE_TTL_SECONDS:
        return _cache["data"]
    empty = {
        "type": "network_layer", "vantage": hub_alias, "observed_at": now,
        "state": "UNAVAILABLE", "ttl_seconds": CACHE_TTL_SECONDS,
        "segments": [], "devices": [], "gateways": [],
        "unregistered": [], "managed": [], "reason": "", "swept_at": 0.0,
    }
    if not hub_alias:
        empty["reason"] = "未配置 hub 别名"
        return empty
    raw = await _ssh_run(hub_alias, _remote_bundle_cmd())
    if not raw.strip():
        empty["reason"] = "采集中枢不可达"
        _cache.update(at=now, data=empty)
        return empty
    ifconfig_text, arp_text, routes_text = _split_bundle(raw)
    neighbors = parse_arp(arp_text)
    routes = parse_routes(routes_text)
    gateways = default_gateways(routes)
    segments = site_segments(parse_ifconfig(ifconfig_text), gateways)

    # 候选地址 = 历史见过的邻居 ∪ 网关 ∪ (到点做一次全网段扫描)
    candidates = set(_candidates)
    candidates.update(n["ip"] for n in neighbors)
    candidates.update(g["ip"] for g in gateways)
    swept = False
    if now - _sweep["at"] >= SWEEP_INTERVAL_SECONDS:
        candidates.update(sweep_targets(segments))
        swept = True
    candidates = {ip for ip in candidates if _usable_ip(ip)}
    ordered = sorted(candidates, key=_ip_key)[:MAX_CANDIDATES]
    _candidates.update(ordered)

    alive: set[str] = set()
    if ordered:
        ping_raw = await _ssh_run(hub_alias, _remote_ping_cmd(ordered))
        alive = {line.strip() for line in ping_raw.splitlines() if _ipv4(line.strip())}
    if alive:
        # ping 会刷新 ARP 表 ⇒ 再读一次, 拿到存活设备的 MAC
        arp_raw = await _ssh_run(hub_alias, "sh -c " + shlex.quote("arp -an 2>/dev/null"))
        refreshed = parse_arp(arp_raw)
        if refreshed:
            neighbors = refreshed

    if facilities is None:
        facilities = load_facilities()
    devices = assign_segments(
        classify(segments, neighbors, gateways, inventory, alive=alive,
                 facilities=facilities), segments)

    # 管理口探测: 只对网络设备(待确认邻居 / 网关 / 已登记设施)打,
    # 已登记的机器是服务器, 与网络设施无关。待确认优先 —— 它们正是"还没定性"的那批。
    unregistered_ips = {d["ip"] for d in devices if d["kind"] == "unregistered"}
    targets = [d["ip"] for d in devices
               if d["kind"] in ("unregistered", "gateway", "facility")]
    targets.sort(key=lambda ip: 0 if ip in unregistered_ips else 1)
    targets = targets[:MAX_PROBE_TARGETS]
    if targets:
        probe_raw = await _ssh_run(hub_alias, _remote_probe_cmd(targets))
        open_map = _parse_probe(probe_raw)
        for d in devices:
            d["admin_ports"] = open_map.get(d["ip"], [])
            if d["kind"] == "unregistered" and d["admin_ports"]:
                d["kind"] = "managed"

    # 离线设施必须带上网段: 不然它在网段视图里没有位置, "清单里有、现场没有"
    # 这件事就只剩一张漂着的表(测试合同: unseen 设施要算进它所属分段)。
    devices += offline_facilities(facilities, devices, segments)
    result = {
        "type": "network_layer", "vantage": hub_alias, "observed_at": now,
        "state": "FRESH", "reason": "",
        "ttl_seconds": CACHE_TTL_SECONDS,
        "segments": segment_rows(devices, segments, gateways),
        "devices": devices, "gateways": gateways,
        "unregistered": [d for d in devices if d["kind"] == "unregistered"],
        "managed": [d for d in devices if d["kind"] == "managed"],
        "swept_at": now if swept else _sweep["at"],
    }
    if swept:
        _sweep["at"] = now
    _cache.update(at=now, data=result)
    return result


def cached_layer(hub_alias: str = "") -> dict:
    """只读缓存里的网络层快照 —— 不触发任何 SSH。

    为什么请求路径要用它而不是 fetch_network():
    采集一次要 20~25s(4 次 SSH 到中枢 + 一次已知网段的批量 ping), 放在
    HTTP 请求里会让"观察/网络"页签等半天(2026-12-04 实测 /api/domains
    偶发 25.2s)。采集交给后台预热循环, 请求只读缓存:
    缓存里没有 ⇒ 明说"尚未采集", 不假装有值, 更不在请求里现采。
    """
    data = _cache.get("data") if isinstance(_cache, dict) else None
    if isinstance(data, dict):
        return data
    return {
        "type": "network_layer", "vantage": hub_alias, "observed_at": 0.0,
        "state": "UNAVAILABLE", "ttl_seconds": CACHE_TTL_SECONDS,
        "segments": [], "devices": [], "gateways": [],
        "unregistered": [], "managed": [], "reason": "尚未采集(后台预热中)", "swept_at": 0.0,
    }
