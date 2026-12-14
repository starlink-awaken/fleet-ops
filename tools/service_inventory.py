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

    为什么需要：root/其他用户的进程，普通用户 lsof 查不到，但端口实际在服务。
    实测 infra-net-01:9443 由 root 的 work-agent nginx 监听，ops 的 lsof 不可见，
    但 curl 得 421（服务在应答）⇒ 用 lsof 判 MISSING 会误报。
    """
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



def _ssh_extra_opts() -> list[str]:
    """采集用 SSH 选项。

    支持 FLEET_SSH_IDENTITY 指定私钥（F4 接班场景：备用机用自己的
    id_ed25519_standby 采集，不复用主中枢私钥 ⇒ 可独立吊销）。
    未设置时行为与原来完全一致（走 ssh 默认 key 选择）。
    """
    ident = os.environ.get("FLEET_SSH_IDENTITY")
    if not ident:
        return []
    return ["-i", ident, "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none"]


def ssh_run(node: str, remote_cmd: str, timeout: int = 25,
            user: str | None = None) -> tuple[int, str, str]:
    dest = f"{user}@{node}" if user else node
    try:
        p = subprocess.run(
            ["ssh", *_ssh_extra_opts(), "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new", "-o", "LogLevel=ERROR", "-o", f"ConnectTimeout=8", dest, remote_cmd],
            # errors="replace"：Windows(Fleet 里的 y7000p)远端输出含 GBK 字节，
            # 严格 utf-8 解码会直接抛 UnicodeDecodeError 让整台机器的采集作废。
            capture_output=True, text=True, timeout=timeout, errors="replace",
        )
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "ssh timeout"
    except Exception as exc:
        return 1, "", str(exc)


def _discover_windows(node: str, user: str | None = None) -> dict:
    """Windows 采集：PowerShell 原生枚举，不依赖 Python。

    实测 win-y7000p-01：`python.exe` 是 Microsoft Store 存根、
    `py -3` 报 "Unable to create process"，因此**不能**沿用 Linux 那套
    "推脚本 + python 执行"。改用 `powershell -EncodedCommand`（base64/UTF-16LE），
    彻底绕开 cmd.exe 的引号与管道解析差异。
    输出结构与 discover_services.py 对齐，后续 reconcile 无需分支。
    """
    import base64
    ps = r"""
$ErrorActionPreference = 'SilentlyContinue'
$out = @()
foreach ($c in (Get-NetTCPConnection -State Listen)) {
  $p = Get-Process -Id $c.OwningProcess -ErrorAction SilentlyContinue
  $n = if ($p) { $p.ProcessName } else { '?' }
  $out += [pscustomobject]@{ bind = [string]$c.LocalAddress; port = [int]$c.LocalPort;
                             pid = [int]$c.OwningProcess; name = [string]$n }
}
$obj = [pscustomobject]@{ ok = $true; host = $env:COMPUTERNAME; scan_via = 'powershell';
                          count = $out.Count; services = $out }
$obj | ConvertTo-Json -Depth 4 -Compress
"""
    b64 = base64.b64encode(ps.encode("utf-16-le")).decode()
    dest = f"{user}@{node}" if user else node
    try:
        p = subprocess.run(
            ["ssh", *_ssh_extra_opts(), "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new", "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=8", dest,
             "powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", b64],
            capture_output=True, text=True, timeout=120, errors="replace",
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "node": node, "error": "powershell timeout"}
    except Exception as exc:
        return {"ok": False, "node": node, "error": str(exc)}

    raw = (p.stdout or "").strip()
    if not raw.startswith("{"):
        return {"ok": False, "node": node,
                "error": f"powershell: {(p.stderr or raw).strip()[:160]}"}
    try:
        d = json.loads(raw)
    except json.JSONDecodeError:
        return {"ok": False, "node": node, "error": "windows: invalid json"}

    # 归一化到 discover_services.py 的条目结构（process/service/bind/port/bind_kind/pids/exposed_via）
    tools_dir = str(Path(__file__).resolve().parent)
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    from discover_services import bind_kind, service_name  # noqa: PLC0415（复用同一套归一化）
    items = d.get("services") or []
    if isinstance(items, dict):  # 单条时 ConvertTo-Json 不返回数组
        items = [items]
    merged: dict[tuple[str, int, str], dict] = {}
    for s in items:
        name = str(s.get("name") or "?")
        port = int(s.get("port") or 0)
        # Windows 动态端口段 49152-65535 是系统临时端口（RPC 端点等）。
        # 实测 20 个监听里 10 个属于此段且全是 svchost/lsass/wininit，
        # 留着会把 :1234(LM Studio) 这类真服务淹没。
        if 49152 <= port <= 65535:
            continue
        addr = f"{s.get('bind')}:{port}"
        kind = bind_kind(addr)
        key = (service_name(name), port, kind)
        if key in merged:
            merged[key]["pids"].append(s.get("pid"))
        else:
            merged[key] = {
                "process": name, "service": service_name(name),
                "bind": str(s.get("bind") or ""), "port": port,
                "bind_kind": kind, "pids": [s.get("pid")], "exposed_via": None,
            }
    svcs = list(merged.values())
    d["services"] = svcs
    d["count"] = len(svcs)
    d["node"] = node
    return d



def _compat36_source() -> str | None:
    """把 discover_services.py 降级成 Python 3.6 可执行源码。

    用途：CentOS 8 之类 EOL 主机只有 3.6.8（实测 aly），而脚本用了
    `from __future__ import annotations`（3.7+）与现代注解（3.9/3.10+），
    原样推送必然 SyntaxError。

    **不改主文件**：主脚本保持现代写法，仅在对老主机时才临时降级。
    做法是 AST 变换（去 __future__、去函数/变量注解），再用
    `ast.parse(..., feature_version=(3, 6))` 预验证——避免"改了但跑不了"。
    """
    import ast as _ast
    try:
        src = DISCOVER.read_text(encoding="utf-8")
        tree = _ast.parse(src)

        class _Strip(_ast.NodeTransformer):
            def visit_ImportFrom(self, n):
                if n.module == "__future__":
                    return None
                return n

            def visit_FunctionDef(self, n):
                self.generic_visit(n)
                n.returns = None
                for a in (list(n.args.args) + list(n.args.kwonlyargs)
                          + list(getattr(n.args, "posonlyargs", []))):
                    a.annotation = None
                if n.args.vararg:
                    n.args.vararg.annotation = None
                if n.args.kwarg:
                    n.args.kwarg.annotation = None
                return n

            visit_AsyncFunctionDef = visit_FunctionDef

            def visit_AnnAssign(self, n):
                self.generic_visit(n)
                if n.value is None:
                    return None
                return _ast.Assign(targets=[n.target], value=n.value, lineno=n.lineno)

            def visit_Call(self, n):
                # subprocess.run 的 capture_output / text 是 3.7+ 参数（3.6 没有）。
                self.generic_visit(n)
                if isinstance(n.func, _ast.Attribute) and n.func.attr == "run":
                    kw_out = []
                    for kw in n.keywords:
                        if kw.arg == "capture_output":
                            for name in ("stdout", "stderr"):
                                kw_out.append(_ast.keyword(
                                    arg=name,
                                    value=_ast.parse("subprocess.PIPE", mode="eval").body))
                        elif kw.arg == "text":
                            kw_out.append(_ast.keyword(arg="universal_newlines", value=kw.value))
                        else:
                            kw_out.append(kw)
                    n.keywords = kw_out
                return n

        out = _ast.unparse(_Strip().visit(tree))
        _ast.parse(out, feature_version=(3, 6))   # 预验证：不通过则不用
        return out
    except Exception:
        return None

def discover_on(node: str, user: str | None = None, os_hint: str | None = None) -> dict:
    """在远端节点跑发现脚本，返回其 JSON。失败时 ok=False。

    **脚本必须自己推**：discover_services.py 是纯 stdlib 单文件，但远端绝大多数
    机器没有本仓 checkout（实测 35 台里只有 7 台有 ~/Project/fleet-ops）。
    原来只在远端找现成文件 ⇒ 28 台被误判成"服务不可达"，掩盖了真实覆盖。
    改为 scp 一份到 /tmp 再跑。
    """
    if (os_hint or "").lower() == "windows":
        return _discover_windows(node, user=user)
    dest = f"{user}@{node}" if user else node
    script = DISCOVER.read_text(encoding="utf-8")
    # 主路径：把脚本通过 stdin 管道写过去再执行（一次往返，不依赖 sftp）。
    # 实测 unit-nas-01(DSM) 的 sftp 被禁、/tmp 不可写，scp 会 Permission denied，
    # 只能用 `ssh dest 'cat > file'` 这种纯流式方式。
    piped = ("cat > \"$HOME/fleet-discover.py\" && "
             "P=$(command -v python3.13 || command -v python3 || command -v python) && "
             "exec \"$P\" \"$HOME/fleet-discover.py\" --json 2>&1")
    try:
        p = subprocess.run(
            ["ssh", *_ssh_extra_opts(), "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new", "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=8", dest, piped],
            input=script, capture_output=True, text=True, timeout=90, errors="replace",
        )
        out = (p.stdout or "").strip()
        if out.startswith("{"):
            d = json.loads(out)
            d["node"] = node
            return d
        first_err = (p.stderr or out).strip()[:160] or f"rc={p.returncode}"
    except subprocess.TimeoutExpired:
        first_err = "ssh timeout"
    except Exception as exc:
        first_err = str(exc)

    # 回退：Windows(y7000p, cmd.exe) 没有 cat，用 scp 推送到 /tmp 再跑。
    loc = "/tmp/fleet-discover.py"
    try:
        subprocess.run(
            ["scp", *_ssh_extra_opts(), "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new", "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=8", "-q",
             str(DISCOVER), f"{dest}:{loc}"],
            capture_output=True, text=True, timeout=40,
        )
    except Exception:
        pass
    remote = (f"P=$(command -v python3.13 || command -v python3 || command -v python) || exit 9; "
              f"$P {loc} --json 2>&1")
    rc, out, err = ssh_run(node, remote, user=user)
    if rc != 0 or not out.strip().startswith("{"):
        detail = (err or out).strip()[:120] or f"rc={rc}"
        # 老解释器（<3.7，如 CentOS 8 的 3.6.8）会因为现代注解 SyntaxError。
        # 用 AST 降级版再试一次——只在失败后触发，正常主机零额外开销。
        compat = _compat36_source()
        if compat:
            piped2 = piped  # 同样的"写文件再跑"
            try:
                p2 = subprocess.run(
                    ["ssh", *_ssh_extra_opts(), "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new", "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=8", dest, piped2],
                    input=compat, capture_output=True, text=True, timeout=90,
                    errors="replace",
                )
                out2 = (p2.stdout or "").strip()
                if out2.startswith("{"):
                    d = json.loads(out2)
                    d["node"] = node
                    d["compat36"] = True
                    return d
            except Exception:
                pass
        return {"ok": False, "node": node,
                "error": f"pipe: {first_err} | scp: {detail}"[:200]}
    try:
        d = json.loads(out)
        d["node"] = node
        return d
    except json.JSONDecodeError:
        return {"ok": False, "node": node, "error": "invalid json"}


def _local_tailnet_ip() -> str | None:
    """本机 tailnet IPv4（用于把"本机"从 ssh 目标里识别出来）。"""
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
        reg_by_host.setdefault(s.get("host"), []).append(s)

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
                # ⚠ lsof 不可见 ≠ 没监听（2026-12-14 实测 infra-net-01:9443）：
                #   9443 是 **root 跑的 work-agent nginx**，ops 用户的 lsof 看不到，
                #   但 nc/curl 通（实测 421 = 服务在应答、只是 Host 白名单拒绝）。
                #   ⇒ MISSSING 前必须用一次 TCP 探测兜底，否则把"权限看不到"
                #     误报成"服务没起"。这与 expose="none" 站 TUN 的豁免同源。
                # 探**远端**地址（不是本机）：reg 里带 address 就是目标 IP
                _addr = reg.get("address") or reg.get("tailnet_ip")
                probe_ok = _tcp_probe(_addr, port) if _addr else False
                if probe_ok:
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
        # scan_errors: "哪台没扫到、为什么"。没有这段时，nodes_scanned 下降会被
        # 误读成"服务挂了"，实际是采集失败——两者必须区分。
        "scan_errors": [
            {"node": d.get("node"), "error": (d.get("error") or "").strip()[:200]}
            for d in discoveries if not d.get("ok")
        ],
        "rows": rows,
    }


def pick_targets(hosts_cfg: dict, registry: dict, only: str | None) -> list[tuple[str, str, str, str]]:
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
                return [(target, h.get("id") or only, h.get("ssh_user") or "", h.get("os") or "")]
        return [(only, only, "", "")]
    reg_hosts = {s.get("host") for s in registry.get("service", []) if s.get("host")}
    in_reg: list[tuple[str, str, str, str]] = []
    others: list[tuple[str, str, str, str]] = []
    for h in hosts_cfg.get("host", []):
        # retired: 创造者已裁决不再纳入运维（如 embp2014 旧机）——
        # 扫描它会持续产生 UNREACHABLE 噪声，掩盖真实缺口。
        if h.get("status") in ("unregistered", "proposed", "retired"):
            continue
        cid = h.get("id")
        if not cid:
            continue
        # 不在 tailnet 的节点（如 nas=home-nas-01 只有 lan_ip 在别的网段）从
        # 中枢永远扫不到。把它们混进"采集失败"会长期污染扫描结果，故直接跳过，
        # 由 off_tailnet() 单列。
        if not h.get("tailnet_ip") and not h.get("tailnet_name"):
            continue
        target = h.get("tailnet_ip") or h.get("access_name") or cid
        item = (target, cid, h.get("ssh_user") or "", h.get("os") or "")
        (in_reg if cid in reg_hosts else others).append(item)
    return in_reg + others


def off_tailnet(hosts_cfg: dict) -> list[dict]:
    """声明了但没有 tailnet 地址的节点——不是故障，是覆盖边界。"""
    out = []
    for h in hosts_cfg.get("host", []):
        if h.get("status") in ("unregistered", "proposed", "retired"):
            continue
        if not h.get("tailnet_ip") and not h.get("tailnet_name") and h.get("id"):
            out.append({"node": h["id"], "reason": "未加入 tailnet（仅有 LAN 地址）"})
    return out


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

    disc = []
    local_ip = _local_tailnet_ip()
    for target, cid, ssh_user, os_hint in targets:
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
        d = discover_on(target, user=ssh_user, os_hint=os_hint)
        d["node"] = cid  # 用规范 id 覆盖远端 hostname，避免后续对账再次失配
        disc.append(d)

    res = reconcile(disc, registry, alias)
    res["off_tailnet"] = off_tailnet(hosts_cfg)

    if args.write:
        STATE.mkdir(parents=True, exist_ok=True)
        (STATE / "service-inventory.json").write_text(
            json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        res["written_to"] = str(STATE / "service-inventory.json")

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
