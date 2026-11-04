#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""从 inventory/hosts.toml 生成下游文件到 generated/。

  inventory_gen.py            校验并打印摘要
  inventory_gen.py --write    写入 generated/
  inventory_gen.py --check    校验 + 对比 generated/ 是否与清单同步(不同步则退出码 1,给 CI/测试用)
"""
from __future__ import annotations

import argparse
import json
import sys

from fleetlib import GENERATED, active, load_inventory, validate

HEADER = "# 由 tools/inventory_gen.py 从 inventory/hosts.toml 生成,请勿手改。\n"


def ssh_config(hosts: list[dict]) -> str:
    """生成可被 `Include` 的 ssh 配置片段。不覆盖已有别名:ssh 取第一个匹配,已有配置在前则优先。"""
    out = [HEADER, "# 使用:在 ~/.ssh/config 末尾加  Include ~/Project/fleet-ops/generated/ssh_config.fleet\n\n"]
    for h in hosts:
        if h["status"] in ("unregistered", "proposed") or h["os"] == "windows":
            continue
        if h["reach"] == "alias":
            continue  # 沿用本机已有别名,不重复定义
        names = [h["id"]] + list(h.get("aliases", []))
        if h.get("ssh_alias"):
            names.append(h["ssh_alias"])
        names = list(dict.fromkeys(names))
        if h["reach"] == "tailnet":
            target = h.get("tailnet_ip") or h["tailnet_name"]
        else:  # lan / via
            target = h["lan_ip"]
        lines = [f"Host {' '.join(names)}", f"    HostName {target}"]
        if h.get("ssh_user"):
            lines.append(f"    User {h['ssh_user']}")
        if h.get("ssh_key"):
            lines += [f"    IdentityFile ~/.ssh/{h['ssh_key']}", "    IdentitiesOnly yes"]
        if h["reach"] == "via":
            lines.append(f"    ProxyJump {h['via']}")
        lines += ["    # TOFU: 首次自动 pin, 之后严格(2026-11-04: mini 等新 hub 首连 lab 网关免手工 keyscan)", "    StrictHostKeyChecking accept-new", "    ServerAliveInterval 30", "    ServerAliveCountMax 3", ""]
        out.append("\n".join(lines) + "\n")
    return "".join(out)


def nodes_json(hosts: list[dict]) -> str:
    """给采集器/看板用的节点清单(不含任何密钥信息)。"""
    keep = ("id", "role", "tier", "zone", "os", "status", "reach", "via", "ssh_alias",
            "tailnet_ip", "lan_ip", "writer_of")
    nodes = [{k: h[k] for k in keep if k in h} for h in hosts]
    return json.dumps({"generated_from": "inventory/hosts.toml", "nodes": nodes},
                      ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def ansible_inventory(hosts: list[dict]) -> str:
    """只含 Linux 且已纳管(active)的机器;经 via 跳板的加 ProxyJump。"""
    managed = [h for h in hosts if h["os"] == "linux" and h["status"] == "active" and h["zone"] != "cloud"]
    lines: list[str] = [HEADER]
    # 主机行必须在任何 [段] 之前(ungrouped),否则会被当成上一个段的内容
    for h in managed:
        # 路由/密钥/跳板归 ssh 配置管(同样由本清单生成),Ansible 只引用 ssh 别名,不重复抄一份。
        # 直接写裸 IP 会绕过 ssh 配置里的 IdentityFile/ProxyJump,导致 publickey 被拒。
        args = [f"ansible_host={h.get('ssh_alias') or h['id']}"]
        if h.get("ssh_user"):
            args.append(f"ansible_user={h['ssh_user']}")
        lines.append(f"{h['id']} " + " ".join(args))
    lines.append("")
    groups: dict[str, list[str]] = {}
    for h in managed:
        groups.setdefault(f"role_{h['role'].replace('-', '_')}", []).append(h["id"])
        groups.setdefault(f"zone_{h['zone']}", []).append(h["id"])
        groups.setdefault(f"tier_{h['tier']}", []).append(h["id"])
    for name in sorted(groups):
        lines.append(f"[{name}]")
        lines += sorted(set(groups[name]))
        lines.append("")
    lines += ["[linux:children]", *(["zone_lab"] if "zone_lab" in groups else []), "",
              "[all:vars]", "ansible_python_interpreter=/usr/bin/python3", ""]
    return "\n".join(lines)


def render(hosts: list[dict]) -> dict[str, str]:
    return {
        "ssh_config.fleet": ssh_config(hosts),
        "nodes.json": nodes_json(hosts),
        "ansible_inventory.ini": ansible_inventory(hosts),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()

    hosts = load_inventory()
    errors = validate(hosts)
    if errors:
        print("清单校验失败:", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 2

    files = render(hosts)
    if args.write:
        GENERATED.mkdir(exist_ok=True)
        for name, text in files.items():
            (GENERATED / name).write_text(text)
        print(f"已写入 {len(files)} 个文件到 {GENERATED}")
    elif args.check:
        stale = [n for n, t in files.items()
                 if not (GENERATED / n).exists() or (GENERATED / n).read_text() != t]
        if stale:
            print(f"generated/ 与清单不同步: {stale}。运行 tools/inventory_gen.py --write", file=sys.stderr)
            return 1
        print("generated/ 与清单同步")
    else:
        zones: dict[str, int] = {}
        for h in hosts:
            zones[h["zone"]] = zones.get(h["zone"], 0) + 1
        print(f"清单通过校验: {len(hosts)} 台 {zones};已纳管 {len(active(hosts))} 台")
    return 0


if __name__ == "__main__":
    sys.exit(main())
