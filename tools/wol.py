#!/usr/bin/env python3
"""Wake-on-LAN: 向 lab 网段广播 magic packet 唤醒物理机。

  wol.py <mac> [mac ...]          直接按 MAC 唤醒
  wol.py --host bot-02 [bot-03]   按 hosts.toml 的 wol_mac 字段唤醒
  wol.py --all                    唤醒清单里所有有 wol_mac 的机器

必须在 lab 网段内的机器上跑(bot-01/unit-studio-01/um870)——UDP 广播不跨网段。
远程用法: ssh bot-01 python3 - < args 详见 README 或 fleet 文档。
2026-11-05: 8 台 bot 群实测 Wake-on: g(重启后保持), MAC 已入册 inventory/hosts.toml。
"""
from __future__ import annotations

import socket
import sys
from pathlib import Path


def wake(mac: str, broadcast: str = "255.255.255.255", port: int = 9) -> None:
    clean = mac.replace(":", "").replace("-", "").strip().lower()
    if len(clean) != 12 or any(c not in "0123456789abcdef" for c in clean):
        raise ValueError(f"非法 MAC: {mac}")
    pkt = bytes.fromhex("ff" * 6 + clean * 16)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    s.sendto(pkt, (broadcast, port))
    s.close()


def macs_from_inventory() -> dict[str, str]:
    """读同仓 inventory/hosts.toml 的 id→wol_mac(免 tomllib 依赖的粗解析, wol_mac 行格式固定)。"""
    path = Path(__file__).resolve().parent.parent / "inventory" / "hosts.toml"
    out: dict[str, str] = {}
    cur = None
    for line in path.read_text().splitlines():
        s = line.strip()
        if s.startswith('id = "'):
            cur = s.split('"')[1]
        elif cur and s.startswith('wol_mac = "'):
            out[cur] = s.split('"')[1]
    return out


def wake_via_relay(mac: str, relay_alias: str) -> bool:
    """经 lab 网段内的机器(bot-01 等)中继广播——MBP/mini 不在 lab 网段, 本地广播发不进去。
    中继机上不需要预装任何东西: wake 逻辑经 python3 -c 传过去。"""
    snippet = (
        "import socket\n"
        f"pkt = bytes.fromhex('ff'*6 + '{mac.replace(':', '').replace('-', '').lower()}'*16)\n"
        "s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
        "s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)\n"
        "for _ in range(3): s.sendto(pkt, ('255.255.255.255', 9))\n"
        "print('relayed')"
    )
    import subprocess
    r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
                        relay_alias, "python3", "-c", snippet], capture_output=True, text=True, timeout=20)
    return r.returncode == 0


def main() -> int:
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return 2
    relay = None
    if args[0] == "--relay":
        relay, args = args[1], args[2:]
    if args[0] in ("--host", "--all"):
        table = macs_from_inventory()
        if args[0] == "--all":
            targets = table
        else:
            targets = {h: table[h] for h in args[1:] if h in table}
            missing = [h for h in args[1:] if h not in table]
            if missing:
                print(f"清单里没有 wol_mac: {' '.join(missing)}", file=sys.stderr)
    else:
        targets = {m: m for m in args}
    ok = True
    for hid, mac in targets.items():
        if relay:
            ok = wake_via_relay(mac, relay) and ok
            print(f"经 {relay} 广播唤醒包: {hid} ({mac}) {'✅' if ok else '❌'}")
        else:
            wake(mac)
            print(f"已广播唤醒包: {hid} ({mac})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
