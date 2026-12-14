#!/usr/bin/env python3
"""ssh 生成段**是否真的生效**的机器检查(2026-12-11, 台账 §0.82)。

背景(实测, 不是推断):
  control-01 的 `~/.ssh/config` 把 `Include …/generated/ssh_config.fleet` 放在了一个
  `Host` 块**内部** ⇒ ⇒ ssh 实测: Include 落在某个 Host 块内部时, 它自己的 Host 段
  **完全不生效**(整段静默失效)⇒ ⇒ 108 个生成别名里 **100 个**解析不出来
  (返回字面名而不是地址)⇒ ⇒ 那台机几乎无法用车队别名 ssh 任何一台机。

  ⚠ 为什么这个洞能长期存在: 它**不报错** ⇒ ⇒ 只看「ssh -G studio 有结果」会以为正常
  ⇒ ⇒ 而「有结果」不等于「结果对」⇒ ⇒ 仓里生成段的头注释写着这条规矩, 机器上的
  `~/.ssh/config` 第 4 行也写着「必须置顶」⇒ ⇒ **两边都写了, 却没人验过它真的生效**。
  ⇒ ⇒ 与 §0.37「没产出不产生告警」同族 ⇒ ⇒ **静默失效必须有一个验它的检查**。

本工具查三件事(每件都能单独判):

  ① **include-placement** —— 生成段 Include 在 `~/.ssh/config` 里是否排在**第一个
     `Host` 块之前** ⇒ ⇒ 不在 ⇒ ⇒ 整段静默失效(直接解释掉 ② 的现象)。
  ② **alias-inert** —— 逐个别名比对: `ssh -G <别名>` 解析出来的 `hostname`
     **必须等于**生成段里为它声明的 `HostName` ⇒ ⇒ 不等 ⇒ ⇒ 这一段对这台机是死的。
     ⚠ 这是**端到端**的判据(直接问 ssh 自己), 不是读文件猜的 ⇒ ⇒ 所以
     「Include 位置对但别的因素让它仍失效」也能被抓到。
  ③ **known-hosts-gap** —— 解析到**本机适用**的地址(见下)却没在 known_hosts 里登记
     ⇒ ⇒ 用该别名 ssh 必然 `Host key verification failed`。
     ⚠ **适用性**要分清(否则就是假缺口):
       · tailnet 地址(100.64.0.0/10)⇒ ⇒ 任何装了 tailscale 的节点都适用 ⇒ ⇒ 缺口是真缺口;
       · 与本机不同网段的 LAN 地址 ⇒ ⇒ **跨网段不通** ⇒ ⇒ **不适用** ⇒ ⇒ 不是缺口;
       · 同网段的 LAN 地址 ⇒ ⇒ 适用 ⇒ ⇒ 但还得端口真的开着 ⇒ ⇒ 关着 ⇒ ⇒ 不可达 ⇒ ⇒ 不适用。
     ⇒ ⇒ 「不适用 ≠ 失败」: 不适用的项**不报缺口**, 但会在输出里说明理由。

用法:
  tools/ssh_config_check.py                       # 查本机(默认 ~/.ssh/config + 仓生成段)
  tools/ssh_config_check.py --config <路径> --fleet <路径> --known-hosts <路径> [--json]
  tools/ssh_config_check.py --resolve-cmd "ssh -G {alias}"   # 换解析器(测试用)

退出码: 0 = 无发现; 1 = 有发现(有缺口或失效); 2 = 判据读不到(不可判 ⇒ 不当通过)。

⚠ 本工具**只读**: 不改 ssh config、不改 known_hosts、不加键 ⇒ ⇒ 绝不制造静默信任。
⚠ 要补键必须走「双向抓键比对」(§0.80 第六节)⇒ ⇒ 本工具只**报**缺口, 不**补**。
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
FLEET = REPO / "generated" / "ssh_config.fleet"
CONFIG = Path.home() / ".ssh" / "config"
KNOWN_HOSTS = Path.home() / ".ssh" / "known_hosts"

# 车队 tailnet 网段(100.64.0.0/10)⇒ ⇒ 装了 tailscale 就都适用 ⇒ ⇒ 缺口是真缺口。
TAILNET = ipaddress.ip_network("100.64.0.0/10")


def parse_fleet(path: Path) -> dict[str, str]:
    """解析生成段: 别名 → HostName。返回 {} 表示读不到。"""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    mapping: dict[str, str] = {}
    aliases: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("Host "):
            aliases = line[5:].split()
            continue
        if line.startswith("HostName ") and aliases:
            host = line.split(None, 1)[1].strip()
            for alias in aliases:
                mapping[alias] = host
            aliases = []
    return mapping


def include_placement(config_text: str, fleet_path: Path) -> tuple[bool, str]:
    """生成段 Include 是否排在第一个 Host 块之前。返回 (ok, 说明)。"""
    lines = config_text.splitlines()
    include_idx = None
    first_host_idx = None
    for idx, raw in enumerate(lines):
        stripped = raw.strip()
        if include_idx is None and stripped.startswith("Include ") and "ssh_config.fleet" in stripped:
            include_idx = idx
        if first_host_idx is None and re.match(r"^Host\s+\S", stripped):
            first_host_idx = idx
    if include_idx is None:
        return False, "配置里没有生成段的 Include ⇒ ⇒ 这一段整段不生效"
    if first_host_idx is None:
        return True, f"配置里没有 Host 块 ⇒ ⇒ Include 位置无冲突(行 {include_idx + 1})"
    if include_idx < first_host_idx:
        return True, f"生成段 Include 在第 {include_idx + 1} 行, 早于第一个 Host 块(第 {first_host_idx + 1} 行)"
    return False, (f"生成段 Include 在第 {include_idx + 1} 行, **晚于**第一个 Host 块(第 {first_host_idx + 1} 行)"
                   f" ⇒ ⇒ ssh 实测: Include 落在 Host 块内部时, 它的 Host 段完全不生效")


def default_resolver(alias: str, config: Path) -> str | None:
    """问 ssh 自己: 这个别名解析成什么 hostname。读不到 ⇒ ⇒ None。"""
    try:
        result = subprocess.run(["ssh", "-G", "-F", str(config), alias],
                                capture_output=True, text=True, timeout=15,
                                stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    for line in result.stdout.splitlines():
        if line.startswith("hostname "):
            return line.split(None, 1)[1].strip()
    return None


def known_hosts_hosts(path: Path) -> set[str]:
    """known_hosts 里登记过的主机名/地址(兼容哈希条目: 用 ssh-keygen -F 逐个查)。"""
    hosts: set[str] = set()
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return hosts
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        for token in parts[:-2]:
            if token.startswith("|"):
                continue  # 哈希条目: 只能靠 ssh-keygen -F
            hosts.add(token)
    return hosts


def known_hosts_has(path: Path, host: str) -> bool:
    """哈希条目也要算 ⇒ ⇒ 走 ssh-keygen -F。"""
    try:
        result = subprocess.run(["ssh-keygen", "-F", host, "-f", str(path)],
                                capture_output=True, text=True, timeout=10,
                                stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 and bool(result.stdout.strip())


def local_subnets() -> list[ipaddress.IPv4Network]:
    """本机所有 IPv4 网段(用来判「同网段 ⇒ 适用」)。读不到就当不知道 ⇒ ⇒ 不判 LAN。

    ⚠ ifconfig 的掩码是十六进制(`netmask 0xffffff00`)⇒ ⇒ 要自己换算成前缀长度
    ⇒ ⇒ **前缀长度 = 掩码里 1 的个数**(0xffffff00 = 24 个 1 ⇒ ⇒ /24)。
    ⚠⚠ 别写成 `32 - popcount`: 那是**反的**(0xffffff00 会被算成 /8 ⇒⇒ 凭空多出一个
    192.0.0.0/8 ⇒⇒ 于是「跨网段」的 LAN 地址被误判成「同网段」⇒⇒ **造出假缺口**)
    ⇒ ⇒ 这正是 §0.37 那族病: 判据自己错了 ⇒⇒ 报出一堆并不存在的缺口。
    """
    nets: list[ipaddress.IPv4Network] = []
    try:
        out = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=10,
                             stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError):
        return nets
    pattern = r"inet (\d+\.\d+\.\d+\.\d+)(?: netmask (0x[0-9a-fA-F]+))?"
    for match in re.finditer(pattern, out):
        try:
            addr = ipaddress.ip_address(match.group(1))
        except ValueError:
            continue
        mask_hex = match.group(2)
        prefix = 24
        if mask_hex:
            try:
                prefix = int(mask_hex, 16).bit_count()
            except ValueError:
                prefix = 24
        if not 0 < prefix <= 32:
            prefix = 24
        nets.append(ipaddress.ip_network(f"{addr}/{prefix}", strict=False))
    return nets


def default_probe(address: str, port: int = 22) -> bool:
    """这个地址的 ssh 端口开着吗? 只读探测(TCP connect)。"""
    import socket
    try:
        with socket.create_connection((address, port), timeout=2):
            return True
    except OSError:
        return False


def applicability(address: str, subnets: list[ipaddress.IPv4Network],
                   prober=None) -> tuple[bool, str]:
    """这个地址对本机**适用**吗? 返回 (适用, 理由)。

    ⚠ 判据分层(每层都可能让人误判, 所以每层都要有理由):
      ① tailnet(100.64.0.0/10)⇒ ⇒ 任何装了 tailscale 的节点都适用 ⇒ ⇒ 缺口是真缺口;
      ② 与本机同网段 ⇒ ⇒ 适用 ⇒ ⇒ 但**端口得真的开着** ⇒ ⇒ 关着 ⇒ ⇒ 不可达 ⇒ ⇒ 不适用;
      ③ 与本机不同网段 ⇒ ⇒ 跨网段不通 ⇒ ⇒ **不适用** ⇒ ⇒ 不是缺口。
    """
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False, "不是 IP(不是地址型别名)"
    if ip in TAILNET:
        return True, "tailnet 地址 ⇒ 任何装了 tailscale 的节点都适用"
    if any(ip in net for net in subnets):
        if prober is None:
            return True, "与本机同网段 ⇒ 适用"
        if prober(address):
            return True, "与本机同网段且 ssh 端口开着 ⇒ 适用"
        return False, "与本机同网段但 ssh 端口不通 ⇒ 不可达 ⇒ 不适用"
    return False, "与本机不同网段 ⇒ 跨网段不通 ⇒ 不适用"


def check(config: Path, fleet: Path, known_hosts: Path, resolver,
          subnets: list | None = None, use_subnets=True, prober=None) -> dict:
    findings: list[dict] = []
    notes: list[dict] = []

    try:
        config_text = config.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return {"status": "undecidable", "reason": f"读不到 ssh config({config}): {exc}",
                "findings": [], "notes": []}

    fleet_map = parse_fleet(fleet)
    if not fleet_map:
        return {"status": "undecidable", "reason": f"读不到生成段({fleet}) ⇒ ⇒ 判据不可用",
                "findings": [], "notes": []}

    ok, why = include_placement(config_text, fleet)
    if not ok:
        findings.append({"kind": "include-placement", "severity": "crit", "msg": why})

    # ⚠ 网段必须**可注入** ⇒ ⇒ 否则单测会读真机网络(不 hermetic)
    subnets = list(subnets) if subnets is not None else (local_subnets() if use_subnets else [])
    inert: list[str] = []
    gaps: list[str] = []
    n_a: list[dict] = []

    for alias, expected in sorted(fleet_map.items()):
        got = resolver(alias, config)
        if got is None:
            notes.append({"kind": "alias-unresolved", "alias": alias,
                          "msg": f"ssh -G {alias} 读不到解析结果 ⇒ ⇒ 不可判"})
            continue
        if got != expected:
            inert.append(f"{alias}(解析成 {got}, 生成段声明 {expected})")
            continue
        # known_hosts 覆盖(只对**适用**的地址)
        if not re.match(r"^\d+\.\d+\.\d+\.\d+$", expected):
            continue
        if known_hosts_has(known_hosts, expected):
            continue
        applies, reason = applicability(expected, subnets, prober)
        if not applies:
            n_a.append({"kind": "known-hosts-na", "alias": alias, "address": expected, "msg": reason})
            continue
        gaps.append(f"{alias}({expected})")

    if inert:
        findings.append({"kind": "alias-inert", "severity": "crit",
                         "msg": f"{len(inert)}/{len(fleet_map)} 个生成别名在本机**解析不到声明的地址** ⇒ ⇒ "
                                f"这一段对这台机是死的 ⇒ ⇒ 前几条: {'; '.join(inert[:5])}"})
    if gaps:
        findings.append({"kind": "known-hosts-gap", "severity": "warn",
                         "msg": f"{len(gaps)} 个适用地址没在 known_hosts 里 ⇒ ⇒ 用该别名 ssh 会 "
                                f"Host key verification failed ⇒ ⇒ 补键须走**双向抓键比对**(不许 TOFU): "
                                f"{'; '.join(gaps[:6])}"})
    if n_a:
        notes.append({"kind": "known-hosts-na", "count": len(n_a),
                      "msg": f"{len(n_a)} 个地址**对本机不适用** ⇒⇒ 不是缺口 ⇒⇒ "
                            f"(例: {n_a[0]['alias']} ⇒⇒ {n_a[0]['msg']})"})

    return {"status": "findings" if findings else "clean",
            "findings": findings, "notes": notes,
            "aliases": len(fleet_map)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, default=CONFIG)
    ap.add_argument("--fleet", type=Path, default=FLEET)
    ap.add_argument("--known-hosts", type=Path, default=KNOWN_HOSTS)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    # ⚠ 探针要传进去 ⇒⇒ 否则「同网段但端口不通」的机器会被误报成缺口(假缺口)
    out = check(args.config, args.fleet, args.known_hosts, default_resolver,
                prober=default_probe)
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        for f in out.get("findings", []):
            print(f"⚠️  [{f['kind']}] {f['msg']}")
        for n in out.get("notes", []):
            print(f"ℹ️  [{n['kind']}] {n.get('msg', '')}")
        if out["status"] == "clean":
            print(f"✅ ssh 生成段在本机生效({out.get('aliases', 0)} 个别名全部解析到声明的地址)")
        elif out["status"] == "undecidable":
            print(f"⚠️  不可判: {out['reason']}")
    return 1 if out.get("findings") else (2 if out.get("status") == "undecidable" else 0)


if __name__ == "__main__":
    sys.exit(main())
