#!/opt/homebrew/bin/python3.13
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

from fleetlib import (GENERATED, NODE_TYPE_LABELS, active, endpoint_reach, lan_aliases, load_endpoints,
                      load_inventory, load_volumes, validate, validate_endpoints,
                      validate_volumes)

HEADER = "# 由 tools/inventory_gen.py 从 inventory/hosts.toml 生成,请勿手改。\n"


def ssh_config(hosts: list[dict]) -> str:
    """生成可被 `Include` 的 ssh 配置片段。不覆盖已有别名:ssh 取第一个匹配,已有配置在前则优先。"""
    out = [HEADER, "# 使用:在 ~/.ssh/config 里加  Include ~/Project/fleet-ops/generated/ssh_config.fleet\n",
           "# ⚠ 必须放在【最前面】(第一个 Host 块之前): ssh 实测 —— Include 落在某个 Host 块【内部】时,\n",
           "#   它自己的 Host 段【完全不生效】(整段静默失效, ssh -G 看别名解析不出来)。\n",
           "#   放最前面 ⇒ 生成条目优先(LAN 优先/tailnet 回退); 手写段仍可覆盖同名(同名时 ssh 取最先匹配到的值)。\n",
           "# lan_alias(如 studio-lan / studio-home-lan): 同网段直连的入口 ⇒ 只在【同网段内】可达, 跨网段不通。\n",
           "#   一台机器可有多个同网段别名 ⇒ 合成同一个 Host 块; 该块带 ConnectTimeout 6,\n",
           "#   使「不在同网段」表现为快速失败(生成段两机共用, LAN 地址在家宽网段本就不可达)。\n\n"]

    def block(names: list[str], target: str, h: dict, *, proxy_jump: str | None = None,
              comment: str | None = None, connect_timeout: int | None = None,
              lan_first: str | None = None) -> str:
        # lan_first(可选): 同网段自动选 LAN, 否则回退 target(tailnet)。
        # 用 `Match exec` 探测 LAN 可达性: 条件块放前面(ssh first-obtained-value-wins),
        # `Match all` 块放最后兜底 tailnet。实测开销 ~6ms/次, 可忽略。
        # 根治"明明同 LAN 却走 tailnet 慢 100 倍"的问题(2026-12-16)。
        if lan_first:
            pat = " ".join(names)
            # ⚠ OpenSSH 语义陷阱(2026-12-16 实测): Host 块内一旦出现 Match,
            #   该 Match 的条件【不再受 Host 限制】, 会泄漏到后续所有别名 ——
            #   原写法 `Host a b` + `Match exec..` + `Match all` + `HostName tailnet`
            #   导致文件里所有别名(含无关主机)都被首个块的 Match all HostName 抢先,
            #   ssh -G 一律解析到错误 IP(实测 unit-nas-01/unit-mac-01 → 100.64.110.118)。
            # ⇒ 修法: 公共关键字留 Host 块, HostName 放进顶层 `Match host <name>` 块,
            #   把主机模式【内嵌到 Match 条件】, 既实现 LAN 优先又不泄漏。
            #   ⚠ `Match host` 只接受【单个】pattern(空格分隔会在第二个被当成 Match 属性而报错),
            #     故每个别名各生成一对 Match 块。
            head = [f"Host {pat}"]
            if h.get("ssh_user"):
                head.append(f"    User {h['ssh_user']}")
            keys = h.get("ssh_keys") or ([h["ssh_key"]] if h.get("ssh_key") else [])
            if keys:
                head += [f"    IdentityFile ~/.ssh/{k}" for k in keys]
                head.append("    IdentitiesOnly yes")
            if proxy_jump:
                head.append(f"    ProxyJump {proxy_jump}")
            if connect_timeout:
                head.append(f"    ConnectTimeout {connect_timeout}")
            if comment:
                head.append(f"    # {comment}")
            head += ["    # TOFU: 首次自动 pin, 之后严格(2026-11-04: mini 等新 hub 首连 lab 网关免手工 keyscan)",
                     "    StrictHostKeyChecking accept-new", "    ServerAliveInterval 30",
                     "    ServerAliveCountMax 3", ""]
            # 同网段 nc:22 探测通 → 走 LAN; 否则回退 tailnet。逐别名 Match 杜绝跨别名泄漏。
            for name in names:
                head += [
                    f'Match host {name} exec "nc -z -G 1 {lan_first} 22 >/dev/null 2>&1"',
                    f"    HostName {lan_first}",
                    f"Match host {name}",
                    f"    HostName {target}",
                ]
            head.append("")
            return "\n".join(head) + "\n"
        lines = [f"Host {' '.join(names)}", f"    HostName {target}"]
        if h.get("ssh_user"):
            lines.append(f"    User {h['ssh_user']}")
        keys = h.get("ssh_keys") or ([h["ssh_key"]] if h.get("ssh_key") else [])
        if keys:
            # 多把钥匙按序输出(双机各自的可用钥匙文件名不同, 不存在的文件 ssh 会跳过);
            # IdentitiesOnly 限定只试列出的这些, 不落入默认钥匙链。
            lines += [f"    IdentityFile ~/.ssh/{k}" for k in keys]
            lines.append("    IdentitiesOnly yes")
        if proxy_jump:
            lines.append(f"    ProxyJump {proxy_jump}")
        if connect_timeout:
            lines.append(f"    ConnectTimeout {connect_timeout}")
        if comment:
            lines.append(f"    # {comment}")
        lines += ["    # TOFU: 首次自动 pin, 之后严格(2026-11-04: mini 等新 hub 首连 lab 网关免手工 keyscan)", "    StrictHostKeyChecking accept-new", "    ServerAliveInterval 30", "    ServerAliveCountMax 3", ""]
        return "\n".join(lines) + "\n"

    for h in hosts:
        # ⚠ 这里**只**跳过 unregistered / proposed(从未核实的)⇒ 它们连 SSH 入口都不该有。
        #   retired(已退役但核实过)**故意保留 SSH 入口**: 退役 = 退出运维面, 不等于
        #   「抹掉实物」⇒ break-glass 时还要能连上去; 且保留 ⇒ generated/ssh_config.fleet
        #   不因退役而漂移(少了这一段会让各机 ssh 别名数凭空变一个, 徒增对账噪音)。
        if h["status"] in ("unregistered", "proposed") or h["os"] == "windows":
            continue
        if h["reach"] == "alias":
            out.append(f"# {h.get('access_name', h['id'])}: 未生成 SSH 新入口；沿用本机 {h['ssh_alias']}，需逐机展开原 SSH 配置后迁移。\n")
            continue  # 沿用本机已有别名,不重复定义
        names = [h["id"]] + list(h.get("aliases", []))
        if h.get("ssh_alias"):
            names.append(h["ssh_alias"])
        if h.get("access_name"):
            names.append(h["access_name"])
        names = list(dict.fromkeys(names))
        if h["reach"] == "tailnet":
            target = h.get("tailnet_ip") or h["tailnet_name"]
        else:  # lan / via
            target = h["lan_ip"]
        # 2026-12-16: tailnet 节点若登记了 LAN IP, 主别名改为"LAN 优先 + tailnet 回退"。
        # 同网段自动走 LAN(实测快 ~100 倍), 跨网段 nc 探测失败自动回退 tailnet。
        # 根治"明明同 LAN 却硬编码走 tailnet"的反复踩坑(冷备 0.4MB/s vs LAN 110MB/s)。
        lan_first = h.get("lan_ip") if (h["reach"] == "tailnet" and h.get("lan_ip")) else None
        out.append(block(names, target, h,
                         proxy_jump=h["via"] if h["reach"] == "via" else None,
                         lan_first=lan_first,
                         comment="LAN 优先(同网段 nc:22 探测通即走 LAN, 否则回退 tailnet)" if lan_first else None))
        # lan_alias: 同一台机器的【同网段直连】入口(与主路径并存), 取代各机手写 ssh config 里的第二份清单。
        # 一台机器可以有多个同网段别名(如 studio-lan / studio-home-lan)⇒ 合成同一个 Host 块。
        lan_names = lan_aliases(h)
        if lan_names and h.get("lan_ip") and h["reach"] != "lan":
            out.append(block(lan_names, h["lan_ip"], h,
                             comment="LAN 直连别名: 同网段内的更短路径(仅同网段可达)",
                             # 生成段两机共用, 而 LAN 地址在家宽网段不可达 ⇒ 给个短超时,
                             # 让「不在同网段」表现为快速失败, 而不是干等默认超时。
                             connect_timeout=6))
    return "".join(out)


def nodes_json(hosts: list[dict]) -> str:
    """给采集器/看板用的节点清单(不含任何密钥信息)。"""
    keep = ("id", "access_name", "display_name", "role", "tier", "zone", "os", "status", "reach", "via", "ssh_alias",
            "tailnet_name", "tailnet_ip", "lan_ip", "writer_of")
    nodes = []
    for h in hosts:
        node = {k: h[k] for k in keep if k in h}
        # 别名原样透传: 别仓(work-agent 端口对账等)要能把 mini/mbp/studio/um870
        # 这类叫法映射到机器 id, 只靠这份 JSON 投影, 不用回去读 TOML。
        node["aliases"] = [str(a) for a in h.get("aliases", [])]
        node["node_types"] = h.get("node_types", [])
        nodes.append(node)
    return json.dumps({"generated_from": "inventory/hosts.toml", "node_type_labels": NODE_TYPE_LABELS, "nodes": nodes},
                      ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def iterm2_fleet_json(hosts: list[dict]) -> str:
    """iTerm 仅消费本清单投影；访问资格与新别名是否可生成分别说明。"""
    rows = []
    for h in hosts:
        # ssh_eligible = 「登记能力是否满足 SSH」(README 的口径), 不是「在不在役」。
        # ⚠ retired **仍然 eligible**: 退役只是退出运维面, 它的 SSH 入口照旧在
        #   ssh_config.fleet 里(见 ssh_config() 里的注释)⇒ 若这里把它标成
        #   ssh_access_state="unavailable", 投影就在说假话(明明能连却说连不上)。
        eligible = (h.get("status") in ("active", "optional", "retired")
                    and ((h.get("os") in ("linux", "macos") and bool(h.get("ssh_alias") or h.get("ssh_user")))
                         or (h.get("os") == "windows" and bool(h.get("ssh_alias")))))
        legacy = h.get("ssh_alias") or h["id"]
        mode = "legacy-alias" if h.get("reach") == "alias" or h.get("os") == "windows" else "generated"
        rows.append({"id": h["id"], "access_name": h.get("access_name"),
                     "display_name": h.get("display_name"), "os": h.get("os"),
                     "zone": h.get("zone"), "status": h.get("status"),
                     "aliases": list(h.get("aliases", [])), "ssh_alias": legacy,
                     "legacy_profile_alias": h.get("legacy_profile_alias") or legacy, "ssh_eligible": eligible,
                     "ssh_target": (legacy if mode == "legacy-alias" else h.get("access_name")) if eligible else None,
                     "ssh_access_state": mode if eligible else "unavailable"})
    return json.dumps({"schema": 1, "generated_from": "inventory/hosts.toml", "hosts": rows},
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


def inventory_md(hosts: list[dict]) -> str:
    """给人看的机器清单(自动生成 ⇒ 不会与 hosts.toml 漂移)。"""
    zone_cn = {"home": "家庭", "lab": "单位/实验", "cloud": "云", "mobile": "随身"}
    status_cn = {"active": "在役", "optional": "可选/可离线", "proposed": "设计中", "unregistered": "未纳管",
                 "retired": "已退役"}
    reach_cn = {"tailnet": "tailnet 直连", "lan": "同网段直连", "via": "经跳板", "alias": "沿用既有别名"}
    order = {"home": 0, "lab": 1, "mobile": 2, "cloud": 3}
    lines = [
        "# 机器清单（自动生成）",
        "",
        "> 由 `tools/inventory_gen.py` 从 `inventory/hosts.toml` 生成 —— **请勿手改**。",
        "> 要改机器请改清单再 `make gen`；本文件是清单的**可读投影**，不是第二个事实源。",
        "",
        f"共 **{len(hosts)}** 台。",
        "",
        "| 统一访问名 / 显示名 | 稳定 id | 别名 | 域 | 角色 | 节点类型 | 层级 | 系统 | 状态 | 可达方式 | 地址 | 原 SSH 入口 |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for h in sorted(hosts, key=lambda x: (order.get(x["zone"], 9), x["id"])):
        aliases = ", ".join(h.get("aliases", []))
        addr = h.get("tailnet_ip") or h.get("lan_ip") or h.get("ip") or h.get("tailnet_name") or "—"
        if h.get("via"):
            addr += f" (经 {h['via']})"
        reach = reach_cn.get(h["reach"], h["reach"])
        if lan_aliases(h):
            reach += f" + 同网段直连({', '.join(lan_aliases(h))})"
        if h["status"] == "unregistered":
            # 未纳管 = 未经核实: 措辞加限定, 别把登记值投影成事实。
            reach += "（待核）"
            addr += "（待核）"
        ssh = f"{h.get('ssh_user', '?')}@{h.get('ssh_alias') or h['id']}"
        node_types_cn = "、".join(NODE_TYPE_LABELS[key] for key in h.get("node_types", []))
        lines.append(
            f"| `{h.get('access_name', h['id'])}` / {h.get('display_name', h['id'])} | `{h['id']}` | {aliases or '—'} | {zone_cn.get(h['zone'], h['zone'])} | {h.get('role', '')} | "
            f"{node_types_cn or '待分类'} | {h.get('tier', '')} | {h.get('os', '')} | {status_cn.get(h['status'], h['status'])} | "
            f"{reach} | {addr} | `{ssh}` |"
        )
    counts: dict[tuple[str, str], int] = {}
    for h in hosts:
        counts[(h["zone"], h["status"])] = counts.get((h["zone"], h["status"]), 0) + 1
    lines += ["", "## 按域 × 状态", "", "| 域 | 状态 | 台数 |", "|---|---|---|"]
    for (z, s), n in sorted(counts.items(), key=lambda kv: (order.get(kv[0][0], 9), kv[0][1])):
        lines.append(f"| {zone_cn.get(z, z)} | {status_cn.get(s, s)} | {n} |")
    noted = [(h["id"], (h.get("notes") or h.get("note") or "").strip()) for h in hosts]
    noted = [(i, n) for i, n in noted if n]
    if noted:
        lines += ["", "## 每台机器的备注（含命名陷阱）", ""]
        for i, n in noted:
            lines.append(f"- **`{i}`** —— {n}")
    return "\n".join(lines) + "\n"


def ports_json(hosts: list[dict], endpoints: list[dict]) -> str:
    """端点台账的机器可读投影 —— 端点维度的唯一台账(端口/地址/协议/可达面)。"""
    by_id = {h["id"]: h for h in hosts}
    rows = []
    for ep in endpoints:
        host = by_id.get(ep.get("host"), {})
        row = {
            "id": ep.get("id"),
            "host": ep.get("host"),
            "port": ep.get("port"),
            "service": ep.get("service"),
            "transport": ep.get("transport"),
            "api": ep.get("api", "none"),
            "bind": ep.get("bind"),
            "reach": endpoint_reach(ep, host),
            "kind": ep.get("kind"),
            "status": ep.get("status", "active"),
            "note": ep.get("note", ""),
        }
        if "health" in ep:
            row["health"] = ep["health"]
        rows.append(row)
    rows.sort(key=lambda r: (r["host"] or "", r["port"] or 0))
    return json.dumps({
        "generated_from": "inventory/hosts.toml",
        "scope_note": "端点台账：机器 × 端点 × 端口的唯一登记处。work-agent 的 ports.json、"
                      "omlxc 的 [[backends]]、omlx-smart-gateway 的 endpoint pool 都应从这里投影，"
                      "不再各写一份。bind 允许回环、* 及该机登记的 Tailnet 和 LAN 地址。"
                      "UDP 通配监听须使用 0.0.0.0 或 :: 显式声明地址族。",
        "endpoints": rows,
    }, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def ports_md(hosts: list[dict], endpoints: list[dict]) -> str:
    """端点台账的人读视图:按服务分组,一眼看清「端口归谁、谁能到」。"""
    by_id = {h["id"]: h for h in hosts}
    reach_cn = {"local": "仅本机", "tailnet": "跨网(tailnet)", "lan": "同网段", "any": "全部接口", "other": "⚠未登记地址"}
    lines = [
        "# 端点台账（自动生成）",
        "",
        "> 由 `tools/inventory_gen.py` 从 `inventory/hosts.toml` 生成 —— **请勿手改**。",
        "> 端口的唯一登记处；改端口请改清单再 `make gen`。",
        "> UDP 通配监听按地址族登记。全部接口描述绑定范围，实际可达性由网络策略决定。",
        "",
        f"共 **{len(endpoints)}** 条端点。",
        "",
        "| 端点 | 机器 | 端口 | 服务 | 绑定地址 | 可达面 | 协议面 | 状态 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for ep in sorted(endpoints, key=lambda e: (e.get("service", ""), e.get("port", 0))):
        host = by_id.get(ep.get("host"), {})
        bind = ep.get("bind", "")
        lines.append(
            f"| `{ep.get('id')}` | `{ep.get('host')}` | {ep.get('port')} | {ep.get('service', '')} | "
            f"`{bind}` | {reach_cn.get(endpoint_reach(ep, host), '?')} | {ep.get('api', 'none')} | "
            f"{ep.get('status', 'active')} |"
        )
    notes = [(e.get("id"), (e.get("note") or "").strip()) for e in endpoints]
    notes = [(i, n) for i, n in notes if n]
    if notes:
        lines += ["", "## 端点备注（含命名陷阱与实测证据）", ""]
        for i, n in notes:
            lines.append(f"- **`{i}`** —— {n}")
    return "\n".join(lines) + "\n"


def omlxc_backends_toml(hosts: list[dict], endpoints: list[dict]) -> str:
    """把带 kind 的端点投影成 omlxc 的 [[backends]] 块。

    omlxc 的适配器按 kind 分派(kind=omlx_app 打 /api/status,kind=lm_studio 打原生面),
    端口写错或 kind 写错 ⇒ 探活失败 ⇒ 每轮打一条 traceback(2026-11-08 实测 ~100KB/分钟)。
    ⇒ 后端列表不再手写, 由端点台账生成。
    """
    by_id = {h["id"]: h for h in hosts}
    blocks = []
    for ep in endpoints:
        kind = ep.get("kind")
        if not kind:
            continue
        if ep.get("status", "active") != "active":
            continue
        host = by_id.get(ep.get("host"), {})
        blocks.append(
            "\n".join([
                "[[backends]]",
                f"id = \"{ep.get('id')}\"",
                f"node_id = \"{ep.get('host')}\"",
                f"kind = \"{kind}\"",
                f"base_url = \"{ep.get('transport', 'http')}://{ep.get('bind')}:{ep.get('port')}\"",
                "protocol_version = \"openai-v1\"",
                "probe_timeout_seconds = 10.0",
                "readiness_probe = \"state\"",
                f"# 投影自 inventory/hosts.toml 的端点 {ep.get('id')}"
                f"（机器 {ep.get('host')} / {host.get('tailnet_name') or ep.get('host')}）",
            ])
        )
    header = ("# 由 tools/inventory_gen.py 从 inventory/hosts.toml 生成,请勿手改。\n"
              "# 部署:拷到 ~/.config/omlxc/ 并 `omlxc daemon reload` 或重启守护。\n"
              "# ⚠ 改端口请改 inventory/hosts.toml 的 [[endpoint]],别改这里。\n\n")
    return header + "\n\n".join(blocks) + ("\n" if blocks else "")


def volumes_json(hosts: list[dict], volumes: list[dict]) -> str:
    """⚠ 卷角色台账的机器可读投影 —— **各机脚本按角色解析时读的就是这份**。

    ⚠⚠⚥ **⚠ 身份是 uuid，卷名(mount)只是它现在长什么样** ⇒ ⇒ 投影里两样都给，
    ⚠ 但**解析口 `tools/volume_resolve.py` 以台账为准**（⚠ 真源优先，投影兜底）。
    ⚠ `deps`（依赖面）也一并投影 ⇒ ⇒ **依赖面里不许写死卷名**（⚠ `{mount}` 占位）。
    """
    by_id = {h["id"]: h for h in hosts}
    rows = []
    for vol in volumes:
        host = by_id.get(vol.get("host"), {})
        rows.append({
            "id": vol.get("id"),
            "host": vol.get("host"),
            "host_aliases": [str(a) for a in host.get("aliases", [])],
            "role": vol.get("role"),
            "uuid": vol.get("uuid"),
            "mount": vol.get("mount"),
            "former_mount": vol.get("former_mount"),
            "protocol": vol.get("protocol"),
            "size_bytes": vol.get("size_bytes"),
            "state": vol.get("state"),
            "purpose": vol.get("purpose", ""),
            "note": vol.get("note", ""),
            "deps": vol.get("deps", []) or [],
        })
    rows.sort(key=lambda r: (r["host"] or "", r["role"] or ""))
    return json.dumps({
        "generated_from": "inventory/hosts.toml",
        "scope_note": "外置卷角色台账的投影：角色 ↔ UUID ↔ 挂载点 ↔ 依赖面。"
                      "⚠ 卷名不是身份，UUID 才是；⚠ 挂载点会随卷改名而漂 ⇒ ⇒ "
                      "各机脚本一律按【角色】解析（tools/volume_resolve.py），不许写死卷名。",
        "volumes": rows,
    }, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def volumes_md(hosts: list[dict], volumes: list[dict]) -> str:
    """⚠ 卷角色台账的人读视图：一眼看清「哪台机的哪个角色是哪块盘、挂在哪」。"""
    by_id = {h["id"]: h for h in hosts}
    lines = [
        "# 外置卷角色台账（自动生成）",
        "",
        "> 由 `tools/inventory_gen.py` 从 `inventory/hosts.toml` 生成 —— **请勿手改**。",
        "> ⚠ **卷名不是身份，UUID 才是**；⚠ 挂载点会随卷改名而漂 ⇒ ⇒ "
        "各机脚本按**角色**解析（`tools/volume_resolve.py`），不许写死 `/Volumes/<卷名>/`。",
        "",
        f"共 **{len(volumes)}** 条卷登记。",
        "",
        "| 卷 | 机器 | 角色 | UUID | 挂载点 | 协议 | 容量 | 状态 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for vol in sorted(volumes, key=lambda v: (v.get("host") or "", v.get("role") or "")):
        host = by_id.get(vol.get("host"), {})
        alias = host.get("tailnet_name") or host.get("ssh_alias") or vol.get("host")
        size = vol.get("size_bytes") or 0
        size_s = ("%.1f TB" % (size / 1e12)) if size >= 1e12 else (
            ("%.1f GB" % (size / 1e9)) if size else "—")
        lines.append(
            f"| `{vol.get('id')}` | `{vol.get('host')}` ({alias}) | `{vol.get('role')}` | "
            f"`{vol.get('uuid') or '—'}` | `{vol.get('mount')}` | {vol.get('protocol') or '—'} | "
            f"{size_s} | {vol.get('state') or '—'} |"
        )
    noted = [(v.get("id"), (v.get("note") or "").strip()) for v in volumes]
    noted = [(i, n) for i, n in noted if n]
    if noted:
        lines += ["", "## 每条卷的备注（含命名陷阱）", ""]
        for i, n in noted:
            lines.append(f"- **`{i}`** —— {n}")
    deps = [(v.get("id"), d) for v in volumes for d in (v.get("deps") or [])]
    if deps:
        lines += ["", "## 依赖面（挂在卷上的活依赖）", "",
                  "| 卷 | 类型 | 路径 | 期望 | 为什么 |", "|---|---|---|---|---|"]
        for vid, d in deps:
            path = d.get("path") or ("<挂载点>/" + str(d.get("rel") or ""))
            expect = d.get("expect_target") or d.get("expect_contains") or "—"
            lines.append(f"| `{vid}` | {d.get('kind')} | `{path}` | `{expect}` | {d.get('why') or ''} |")
    return "\n".join(lines) + "\n"


def render(hosts: list[dict], endpoints: list[dict] | None = None,
           volumes: list[dict] | None = None) -> dict[str, str]:
    endpoints = endpoints if endpoints is not None else []
    volumes = volumes if volumes is not None else []
    return {
        "ssh_config.fleet": ssh_config(hosts),
        "nodes.json": nodes_json(hosts),
        "iterm2-fleet.json": iterm2_fleet_json(hosts),
        "ansible_inventory.ini": ansible_inventory(hosts),
        "INVENTORY.md": inventory_md(hosts),
        "ports.json": ports_json(hosts, endpoints),
        "PORTS.md": ports_md(hosts, endpoints),
        "omlxc_backends.toml": omlxc_backends_toml(hosts, endpoints),
        "volumes.json": volumes_json(hosts, volumes),
        "VOLUMES.md": volumes_md(hosts, volumes),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()

    hosts = load_inventory()
    endpoints = load_endpoints()
    volumes = load_volumes()
    errors = validate(hosts) + validate_endpoints(hosts, endpoints) + validate_volumes(hosts, volumes)
    if errors:
        print("清单校验失败:", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 2

    files = render(hosts, endpoints, volumes)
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
        print(f"清单通过校验: {len(hosts)} 台 {zones};已纳管 {len(active(hosts))} 台;"
              f"外置卷登记 {len(volumes)} 条")
    return 0


if __name__ == "__main__":
    sys.exit(main())
