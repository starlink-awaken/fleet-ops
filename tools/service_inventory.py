#!/usr/bin/env python3
"""服务清单聚合与对账：全舰队「在跑的服务」 ↔ 注册表（策略）。

## 解决什么问题

用户的核心痛点：「服务/任务越来越多，不知道哪个挂了、不可用，但**不感知**」。

根因是**两个来源没对上账**：
- 事实来源：每台机器上真实在监听的端口（`tools/discover_services.py`）
- 策略来源：`config/tailscale-service-registry.toml`（人工登记的暴露面）

本脚本把两者对账，产出三态：

| 状态 | 含义 | 处置方向 |
|---|---|---|
| `OK` | 已登记 + 确实在监听 | 正常 |
| `UNREGISTERED` | 在监听但没登记 | **新的不感知缺口**：要么登记，要么明确"不对外" |
| `MISSING` | 已登记但没监听 | **故障或按设计停服**（看 expected 字段） |

## 数据来源

- 节点清单：`inventory/hosts.toml`（唯一设备事实源，不另建清单）
- 每台节点：SSH 执行 `discover_services.py --json`
- 注册表：`config/tailscale-service-registry.toml`

## 用法

    python3 tools/service_inventory.py                 # 人类可读摘要
    python3 tools/service_inventory.py --json          # 机器可读
    python3 tools/service_inventory.py --node unit-mac-03   # 只扫一台
    python3 tools/service_inventory.py --write         # 落盘到 state（供观察台读）

注意：本脚本**只读**，不改任何注册表；补登记是人工决策。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import socket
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
HOSTS = REPO / "inventory" / "hosts.toml"
REGISTRY = REPO / "config" / "tailscale-service-registry.toml"
STATE = Path.home() / ".local" / "state" / "fleet-ops"
DISCOVER = REPO / "tools" / "discover_services.py"

# 扫描时跳过"不是业务服务"的项，减少误报。这是**展示过滤**，不影响对账结论。
# 依据：实测各机都会出现这些 macOS 系统进程，它们不是"被运维的服务"。
NOISE_PROCS = {
    # macOS 系统进程
    "rapportd", "wpscloudsvr", "ControlCenter", "Orca", "Google Chrome",
    "WeChat", "DoubaoWork Browser", "zed", "codex", "opencode", "omp",
    "lingxi", ".cline", "rsrs", "zg.exe", "gvproxy", "krunkit",
    "mDNSResponder", "sharingd", "SystemUIServer", "Spotlight", "AirPlayUIAgent",
    # Linux / PVE 宿主系统服务（unit-hv-04 实测会出这些）
    "sshd", "rpcbind", "systemd", "spiceproxy", "pveproxy", "pvedaemon",
    "pmxcfs", "corosync", "kvm", "qemu-system-x86_64", "chronyd", "rsyslogd",
}

# 临时/动态端口：模型加载器等会随机占高端口（实测 lm-studio/llama-server
# 各占两个 4xxxx-6xxxx 端口，每轮变化），登记它们没有意义。
EPHEMERAL_MIN_PORT = 40000
EPHEMERAL_PROCS = {"lm-studio", "llama-server", "python"}


def _tcp_probe(addr: str | None, port: int, timeout: float = 3.0) -> bool:
    """目标地址的端口是否可 TCP 连上（兜底 lsof 因权限看不见的情况）。

    实测 infra-net-01:9443 由 root 的 work-agent nginx 监听，
    ops 的 lsof 不可见但 curl 得 421（在应答）⇒ 用 lsof 判 MISSING 会误报。
    """
    if not addr:
        return False
    try:
        with socket.create_connection((addr, int(port)), timeout=timeout):
            return True
    except Exception:  # noqa: BLE001
        return False


def is_noise(svc: dict) -> bool:
    port = svc.get("port") or 0
    proc = svc.get("process") or ""
    if proc in NOISE_PROCS:
        return True
    # 高端口 + 模型类进程 => 临时端口，不算业务服务
    if port >= EPHEMERAL_MIN_PORT and svc.get("service") in EPHEMERAL_PROCS:
        return True
    return False


def load_toml(path: Path) -> dict:
    if tomllib is None or not path.exists():
        return {}
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def ssh_run(node: str, remote_cmd: str, timeout: int = 25,
            user: str | None = None,
            stdin_data: str | None = None,
            ssh_config: str | None = None) -> tuple[int, str, str]:
    """在远端执行命令。stdin_data 非空时作为远端 stdin（用于推送脚本）。"""
    dest = f"{user}@{node}" if user else node
    # accept-new：非交互 BatchMode 下首次连接的 tailnet 新节点不因 ask 提示失败；已登记主机换钥仍拒绝。
    cmd = ["ssh"]
    if ssh_config:
        cmd += ["-F", ssh_config]
    cmd += ["-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
            "-o", "StrictHostKeyChecking=accept-new", "-o", "LogLevel=ERROR"]
    # 调用方（standby_uptime / f4-dataplane-drill / collector-guard）契约传入 FLEET_SSH_IDENTITY；
    # 此前未实现导致备用机退回默认私钥大量 Permission denied（2026-12-31 实测备用机仅 1/35 节点可达）。
    identity = (os.environ.get("FLEET_SSH_IDENTITY") or "").strip()
    if identity:
        cmd += ["-i", os.path.expanduser(os.path.expandvars(identity)), "-o", "IdentitiesOnly=yes"]
    cmd += [dest, remote_cmd]
    try:
        p = subprocess.run(
            cmd,
            # errors="replace"：Windows 节点（y7000p）的 ssh 输出是 GBK/CP936，
            #   默认 UTF-8 严格解码会抛 UnicodeDecodeError ⇒ 整台被判不可达（实测）。
            #   替换非法字节即可继续解析（JSON 本身是 ASCII/UTF-8）。
            capture_output=True, text=True, timeout=timeout,
            input=stdin_data, errors="replace",
        )
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "ssh timeout"
    except Exception as exc:
        return 1, "", str(exc)


def discover_on(node: str, user: str | None = None,
                legacy_py36: bool = False,
                ssh_config: str | None = None) -> dict:
    """在远端节点跑发现脚本，返回其 JSON。失败时 ok=False。"""
    # LC_ALL=C：远端如果是 UTF-8 locale 缺失的 Linux，bash 会往 stderr 打
    # "setlocale: LC_ALL: cannot change locale" ⇒ 污染错误判定（实测 4 台）。
    # 形状与 hosts/unit-mac-04/ssh/collector_guard.sh 的允许项**逐字节一致**
    # （守卫注释：发送方改形状必须同步改那里，否则 04 的服务面再次变瞎）。
    # 关键点：
    #   · 脚本推到 $HOME/fleet-discover.py（不是仓库目录）
    #   · 用 `cat >` 接 stdin，再 exec 执行
    #   · LC_ALL=C 抑制远端 locale 警告；2>&1 让错误可见
    # ⚠ 必须与守卫允许项**逐字节一致**（守卫是按完整字符串匹配的）：
    #   'cat > "$HOME/fleet-discover.py" && P=$(command -v python3.13 || command -v python3 || command -v python) && exec "$P" "$HOME/fleet-discover.py" --json 2>&1'
    # 所以这里**不能**加 export LC_ALL 前缀或改 2>&1 位置 —— 一旦不一致，
    # unit-mac-04 的强制命令会直接 deny（实测踩到）。
    # locale 污染改由本机侧解析容错吸收（见 ssh_run 的 errors="replace"）。
    remote = (
        'cat > "$HOME/fleet-discover.py" && '
        'P=$(command -v python3.13 || command -v python3 || command -v python) && '
        'exec "$P" "$HOME/fleet-discover.py" --json 2>&1'
    )
    # 老解释器兼容（2026-12-15）：aly = CentOS8 / Python 3.6.8，
    # `from __future__ import annotations` 在 3.6 是 SyntaxError。
    # 实测去掉该行后 3.6 语法完全兼容（ast.parse feature_version=(3,6) 通过），
    # 因为脚本注解本就只按字符串求值。**只在推送内容里剔**，
    # 不改远端命令形状（collector-guard 逐字节匹配，改形状会 deny）。
    try:
        _script = DISCOVER.read_text(encoding="utf-8")
        if legacy_py36:
            # 完整 3.6 降级：future 行 + 内建泛型注解 + capture_output/text。
            # 只影响推送内容，不改远端命令形状（collector-guard 逐字节匹配）。
            try:
                from py36_compat import downgrade
                _script = downgrade(_script)
            except Exception:  # noqa: BLE001
                import re as _re
                _script = _re.sub(r"^from __future__ import annotations\n", "",
                                  _script, flags=_re.M)
    except OSError:
        _script = None
    rc, out, err = ssh_run(node, remote, user=user, stdin_data=_script, ssh_config=ssh_config)
    if rc != 0 or not out.strip().startswith("{"):
        return {"ok": False, "node": node, "error": (err or out).strip()[:160] or f"rc={rc}"}
    try:
        d = json.loads(out)
        d["node"] = node
        return d
    except json.JSONDecodeError:
        return {"ok": False, "node": node, "error": "invalid json"}


def _local_tailnet_ip() -> str | None:
    """本机 tailnet IPv4（用于把"本机"从 ssh 目标里识别出来）。

    2026-12-22: 改用 tools/tailscale_runtime.py。原来硬编码
    `/opt/homebrew/bin/tailscale` + brew socket，在 MBP/其他 macOS 上直接
    return None，会让"本机"识别失效（与 unit-mac-04 同类双真源问题）。
    """
    try:
        from tailscale_runtime import tailscale_command
    except ModuleNotFoundError:
        from tools.tailscale_runtime import tailscale_command
    try:
        cmd = tailscale_command("ip", "-4")
    except FileNotFoundError:
        return None
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    except Exception:
        return None
    if p.returncode == 0:
        for line in p.stdout.splitlines():
            if line.strip().startswith("100."):
                return line.strip()
    return None


def build_alias_map(hosts_cfg: dict) -> dict[str, str]:
    """名字 -> 规范 id 的映射（四码合一：id / access_name / tailnet_name / OS hostname）。

    **必须做这层归一化**：发现脚本报的是 OS hostname（unit-mac-02），而注册表用 id
    （unit-studio-01）；不映射会导致对账静默失配——同一台机器被当成两台（2026-12-11 实测）。
    """
    m: dict[str, str] = {}
    for h in hosts_cfg.get("host", []):
        cid = h.get("id")
        if not cid:
            continue
        for name in (h.get("id"), h.get("access_name"), h.get("tailnet_name")):
            if name:
                m[name] = cid
    return m


def norm_host(name: str | None, alias: dict[str, str]) -> str | None:
    if not name:
        return name
    return alias.get(name, name)


def reconcile(discoveries: list[dict], registry: dict,
              alias: dict[str, str] | None = None) -> dict:
    """把发现结果与注册表对账。"""
    alias = alias or {}
    # 注册表索引：host -> [(name, port, expose, expected)]
    reg_by_host: dict[str, list[dict]] = {}
    for s in registry.get("service", []):
        # registry.host 常写 tailnet/access 名（如 home-mac-01 / unit-ops-01），必须同样归一到
        # hosts.toml 规范 id（control-01 / infra-ops-01），否则与下方 norm_host(raw_node) 失配全判 UNREGISTERED。
        reg_by_host.setdefault(norm_host(s.get("host"), alias), []).append(s)

    rows: list[dict] = []
    for disc in discoveries:
        raw_node = disc.get("node") or disc.get("host")
        node = norm_host(raw_node, alias)   # hostname -> 规范 id，避免与注册表失配
        if not disc.get("ok"):
            rows.append({"node": node, "status": "UNREACHABLE",
                         "detail": disc.get("error", "")})
            continue
        listening = {(s["port"]): s for s in disc.get("services", [])}
        registered = reg_by_host.get(node) or []
        reg_ports = {s.get("local_port"): s for s in registered}

        # 已登记
        for port, reg in reg_ports.items():
            if port in listening:
                rows.append({
                    "node": node, "port": port, "name": reg.get("name"),
                    "status": "OK",
                    "expose": reg.get("expose"),
                    "exposed_via": listening[port].get("exposed_via"),
                    "registered": True,
                })
            else:
                expected = reg.get("expected")
                # expose="none" 是"登记了端口事实但明确不对外"的条目。
                # 它们可能由 TUN/userspace 方式提供（实测 Clash 的 7890/9090
                # lsof 看不到但 nc 通），用 lsof 判 MISSING 会误报。
                if reg.get("expose") == "none" and expected != "stopped":
                    rows.append({
                        "node": node, "port": port, "name": reg.get("name"),
                        "status": "NOT_EXPOSED_UNSEEN",
                        "expose": "none",
                        "note": "不对外；lsof 不可见（可能 TUN/userspace），不判故障",
                    })
                    continue
                # lsof 不可见 ≠ 没监听：MISSING 前先做一次 TCP 探测兜底
                _addr = reg.get("address") or reg.get("tailnet_ip")
                if _tcp_probe(_addr, port):
                    rows.append({
                        "node": node, "port": port, "name": reg.get("name"),
                        "status": "LISTENING_UNSEEN",
                        "expose": reg.get("expose"),
                        "expected": expected,
                        "note": "lsof 不可见但 TCP 可连（可能 root 进程/其他用户）",
                    })
                    continue
                rows.append({
                    "node": node, "port": port, "name": reg.get("name"),
                    "status": "MISSING",
                    "expose": reg.get("expose"),
                    "expected": expected,
                    "by_design": expected == "stopped",
                })

        # 在监听但未登记
        for port, svc in listening.items():
            if port in reg_ports:
                continue
            # 噪声过滤必须**无条件**应用：系统进程（ControlCenter/rapportd 等）
            # 往往绑 wildcard，若只在 loopback 过滤会漏掉它们（2026-12-11 实测）。
            if is_noise(svc):
                continue
            rows.append({
                "node": node, "port": port,
                "name": svc.get("service"),
                "process": svc.get("process"),
                "status": "UNREGISTERED",
                "exposed_via": svc.get("exposed_via"),
                "bind_kind": svc.get("bind_kind"),
                "registered": False,
            })

    counts: dict[str, int] = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1

    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "nodes_scanned": sum(1 for d in discoveries if d.get("ok")),
        "nodes_total": len(discoveries),
        "counts": dict(sorted(counts.items(), key=lambda kv: -kv[1])),
        "rows": rows,
    }


def pick_targets(hosts_cfg: dict, registry: dict, only: str | None) -> list[tuple[str, str, str]]:
    """返回 [(ssh 目标, 规范 id, ssh 用户)]。

    ssh 目标优先用 **tailnet_ip**：access_name 可能解析不到（unit-studio-01 的
    hostname 解析失败，但 100.124.50.75 可连），用 IP 更稳。
    **必须带 ssh_user**：不同节点用户不同（exec-host-01=root, unit-net-01=ops），
    用裸目标会退回当前用户名，导致 Permission denied 被误判成"服务不可达"。
    """
    if only:
        for h in hosts_cfg.get("host", []):
            if only in (h.get("id"), h.get("tailnet_name"), h.get("access_name")):
                target = h.get("tailnet_ip") or h.get("access_name") or only
                return [(target, h.get("id") or only, h.get("ssh_user") or "")]
        return [(only, only, "")]
    _alias = build_alias_map(hosts_cfg)
    reg_hosts = {norm_host(s.get("host"), _alias)
                 for s in registry.get("service", []) if s.get("host")}
    in_reg: list[tuple[str, str, str]] = []
    others: list[tuple[str, str, str]] = []
    for h in hosts_cfg.get("host", []):
        # retired: 创造者已裁决不再纳入运维（如 embp2014 旧机）——
        # 扫描它会持续产生 UNREACHABLE 噪声，掩盖真实缺口。
        if h.get("status") in ("unregistered", "proposed", "retired"):
            continue
        # ⚠ `collect = "skip"`：显式声明"该机无独立 SSH 入口、不参与扫描"。
        #   为什么不用 retired：它仍是 active 的生产观测实例，只是管理路径
        #   是 pct exec 而非 SSH（实测 22 端口 OPEN 但 publickey 被拒）。
        #   标 retired 会歪曲事实；标 skip 只表达"采不到"。
        #   否则每次扫描都产生 UNREACHABLE 噪声，掩盖真实缺口（见上条注释同理）。
        if h.get("collect") == "skip":
            continue
        cid = h.get("id")
        if not cid:
            continue
        target = h.get("tailnet_ip") or h.get("access_name") or cid
        item = (target, cid, h.get("ssh_user") or "")
        (in_reg if cid in reg_hosts else others).append(item)
    return in_reg + others


TRACKED_SELF_FILES = (
    "tools/service_inventory.py",
    "tools/discover_services.py",
    "inventory/hosts.toml",
    "config/tailscale-service-registry.toml",
)


def _discover_with_via_fallback(target: str, cid: str, ssh_user: str | None,
                                legacy: bool, meta: dict):
    """先直连；若主机声明 reach=via（ShieldsUp 沙箱等阻断入站）且仓内有 ssh_config.fleet，回退用别名走配置内 ProxyJump。"""
    d = discover_on(target, user=ssh_user, legacy_py36=legacy)
    if not d.get("ok") and meta.get("reach") == "via" and meta.get("via"):
        cfg = REPO / "generated" / "ssh_config.fleet"
        if cfg.is_file():
            d2 = discover_on(cid, user=ssh_user, legacy_py36=legacy, ssh_config=str(cfg))
            if d2.get("ok"):
                return d2
    return d


def _self_shas() -> dict[str, str | None]:
    """自报当前脚本与清单文件 SHA-256，供备用可用性采样在不新增 SSH 命令前提下做漂移比对。"""
    out: dict[str, str | None] = {}
    for rel in TRACKED_SELF_FILES:
        p = REPO / rel
        out[rel] = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None
    return out


def _write_inventory_state(state_dir: Path, res: dict) -> Path:
    """同目录写临时文件后原子替换，防读端并发读到半截 JSON。"""
    state_dir.mkdir(parents=True, exist_ok=True)
    target = state_dir / "service-inventory.json"
    tmp = state_dir / ".service-inventory.json.tmp"
    tmp.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)
    return target


def main() -> int:
    ap = argparse.ArgumentParser(description="服务清单聚合与对账")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--node", help="只扫一台")
    ap.add_argument("--write", action="store_true", help="落盘到 state（供观察台）")
    ap.add_argument("--max-nodes", type=int, default=0, help="限制扫描台数（调试用）")
    args = ap.parse_args()

    hosts_cfg = load_toml(HOSTS)
    registry = load_toml(REGISTRY)
    if not hosts_cfg:
        print(f"[FAIL] 无法读取 {HOSTS}", file=sys.stderr)
        return 2

    alias = build_alias_map(hosts_cfg)
    me = os.uname().nodename.split(".")[0]
    targets = pick_targets(hosts_cfg, registry, args.node)
    if args.max_nodes:
        targets = targets[:args.max_nodes]
    # cid -> notes（判断老解释器用）
    _legacy_meta = {x.get("id"): x
                    for x in (hosts_cfg.get("host") or []) if x.get("id")}

    disc = []
    local_ip = _local_tailnet_ip()
    for target, cid, ssh_user in targets:
        # 本机直接跑（用 tailnet IP 判定，MBP 的 hostname 与 id 不同）
        if target == local_ip or cid == alias.get(me):
            try:
                p = subprocess.run([sys.executable, str(DISCOVER), "--json"],
                                   capture_output=True, text=True, timeout=60)
                obj = json.loads(p.stdout)
                obj["node"] = cid
                disc.append(obj)
            except Exception as exc:
                disc.append({"ok": False, "node": cid, "error": f"local discover failed: {exc}"})
            continue
        # legacy_py36：按清单 notes 判断是否老解释器（目前只有 aly 是 CentOS8/Py3.6）
        # 显式字段优先（legacy_python = "3.6"），否则退回 notes 关键词
        _meta = _legacy_meta.get(cid) or {}
        _lp = str(_meta.get("legacy_python") or "")
        _notes = str(_meta.get("notes") or "").lower()
        _legacy = _lp.startswith("3.6") or "centos" in _notes or "python 3.6" in _notes
        d = _discover_with_via_fallback(target, cid, ssh_user, _legacy, _meta)
        d["node"] = cid  # 用规范 id 覆盖远端 hostname，避免后续对账再次失配
        disc.append(d)

    res = reconcile(disc, registry, alias)
    res["script_shas"] = _self_shas()

    if args.write:
        written = _write_inventory_state(STATE, res)
        res["written_to"] = str(written)

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    print(f"=== 服务清单对账（{res['nodes_scanned']}/{res['nodes_total']} 节点可达）===")
    print(f"  {res['counts']}")
    unreg = [r for r in res["rows"] if r["status"] == "UNREGISTERED"]
    missing = [r for r in res["rows"] if r["status"] == "MISSING"]
    unreach = [r for r in res["rows"] if r["status"] == "UNREACHABLE"]

    if missing:
        print(f"\n  ⚠ 已登记但无监听（{len(missing)}）—— 故障或按设计停服：")
        for r in missing:
            tag = " [设计停服]" if r.get("by_design") else " [需确认]"
            print(f"    {r['node']:16s} :{r['port']:<6} {r.get('name',''):<24}{tag}")
    if unreg:
        print(f"\n  🆕 在监听但未登记（{len(unreg)}）—— 不感知缺口：")
        for r in unreg:
            print(f"    {r['node']:16s} :{r['port']:<6} {r.get('name',''):<20} "
                  f"暴露={r.get('exposed_via') or 'loopback'}")
    if unreach:
        print(f"\n  ⛔ 不可达节点（{len(unreach)}）：")
        for r in unreach:
            print(f"    {r['node']:16s} {r.get('detail','')[:70]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
