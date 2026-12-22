#!/usr/bin/env python3
"""把 Tailscale 服务注册表下发到各节点（node-scoped serve）。

职责：
  按 config/tailscale-service-registry.toml 的 expose 字段分支处理：
    serve  → SSH 到目标主机执行 `tailscale serve --bg --http=<port> <target>`；已由 VIP 服务提供则不重复下发
    native → 有 vip 时按 VIP+health_path 验活；无 vip 才验证该端口在 tailnet 上可达（不 serve）
    none   → 跳过（安全边界，不扩散攻击面）
    expected = "stopped" 的条目 → 按设计态停服处理，check 与 apply 都不探测、不下发

设计约束：
  - 幂等：已存在的 serve 配置不重复下发（先读 serve status 比对）。
  - 自适应：各机 tailscale 安装方式不同（brew 走自定义 socket，Linux 走默认），
    脚本在远端探测可用调用方式，不硬编码路径。
  - 只读优先：--check 只比对不下发，供巡检/CI 使用。
  - 不改任何权威：端口事实仍以 inventory/hosts.toml 为准，本脚本只应用暴露策略。

用法：
    python3 tools/apply_tailscale_services.py --check
    python3 tools/apply_tailscale_services.py --apply
    python3 tools/apply_tailscale_services.py --apply --only hawkui-fleet
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
REGISTRY = REPO / "config/tailscale-service-registry.toml"
INVENTORY = REPO / "inventory/hosts.toml"

# 2026-12-22 §0.91 同源: 本机 tailscale 调用统一走 runtime(bin+socket)。
try:  # 同目录导入(tools/ 作为脚本目录时)
    from tailscale_runtime import tailscale_command as _ts_cmd_impl  # type: ignore[import-not-found]
except ModuleNotFoundError:
    try:
        from tools.tailscale_runtime import tailscale_command as _ts_cmd_impl  # type: ignore[import-not-found]
    except ModuleNotFoundError:
        _ts_cmd_impl = None  # type: ignore[assignment]


def _ts_cmd(*args: str) -> list[str] | None:
    """构造一次 tailscale 调用；**取不到就返回 None，不抛异常**。

    ⚠ 2026-12-22 §5.9 二十五：runtime 的 tailscale_command() 在
    「本机没有 tailscale CLI」时抛 FileNotFoundError（require_binary=True 的语义），
    而「本机没装 tailscale」是合法状态（CI runner / 非 tailscale 节点）
    ⇒ 工具不该因此整条崩掉。两个调用点写的都是 if cmd is not None:
    ⇒ 在这个接缝上把异常翻译成 None，调用点一行都不用改。
    """
    if _ts_cmd_impl is None:
        # runtime 不可用时退回 PATH 上的 tailscale（无 socket 注入）。
        return ["tailscale", *args]
    try:
        return _ts_cmd_impl(*args)
    except FileNotFoundError:
        return None


def load_hosts() -> dict[str, dict]:
    """host id -> 清单条目（含 ssh_alias / access_name / aliases / tailnet_ip 等）。"""
    data = tomllib.loads(INVENTORY.read_text(encoding="utf-8"))
    return {h["id"]: h for h in data.get("host", []) if h.get("id")}


def local_ips() -> set[str]:
    """本机 tailnet/回环地址集合，用于判断"目标就是本机"（免 SSH）。

    ⚠ 2026-12-22 §0.91 同源: 走 tailscale_runtime 解析 bin+socket，不再把
      `/opt/homebrew/bin/tailscale` 写死（换机/换 socket 会静默失效）。
    """
    ips = {"127.0.0.1", "::1"}
    # ⚠ 2026-12-22 §5.9 二十五：解析调用也必须在 try 里。
    #   tailscale_runtime.tailscale_command() 在**本机没有 tailscale CLI** 时
    #   会抛 FileNotFoundError（require_binary=True 的语义）——
    #   「本机没装 tailscale」是合法状态（CI runner / 非 tailscale 节点），
    #   以前 try 只包住 subprocess.run ⇒ 解析阶段的异常直接冒出去，
    #   apply_tailscale_services 在这类机器上整条崩（CI 的 ERROR 就是这么来的）。
    #   ⇒ 解析与执行一起兜住：取不到 tailnet 地址就只当没有，回环仍然成立。
    try:
        cmd = _ts_cmd("ip", "-4")
        if cmd:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=8)
            if p.returncode == 0:
                ips.update(p.stdout.split())
    except Exception:
        pass
    return {i for i in ips if i}


_TARGET_CACHE: dict[str, str | None] = {}
LOCAL_IPS: set[str] = set()


def resolve_target(hid: str, host_entry: dict, address: str | None) -> str | None:
    """解析可用的执行目标：本机返回 ("local")，否则返回可连通的 SSH 别名。

    清单里的 ssh_alias 有一部分已过期（如 mbp-ts/studio-ts 在 ~/.ssh/config 中不存在），
    因此依次实测 ssh_alias → access_name → id → aliases，取第一个连得上的。
    """
    if hid in _TARGET_CACHE:
        return _TARGET_CACHE[hid]

    if address and address in LOCAL_IPS:
        _TARGET_CACHE[hid] = "local"
        return "local"

    candidates = []
    for key in ("ssh_alias", "access_name"):
        if host_entry.get(key):
            candidates.append(host_entry[key])
    candidates.append(hid)
    candidates.extend(host_entry.get("aliases") or [])

    seen = set()
    for cand in candidates:
        if not cand or cand in seen:
            continue
        seen.add(cand)
        # 探测命令须跨 shell：home-pc-01 默认 shell 是 cmd.exe，`true` 会报
        # 「不是内部或外部命令」并返回 1（2026-12-17 实测 rc=1），该机因此恒判不可达；
        # `exit 0` 在 cmd / POSIX sh 上均返回 0（实测 home-pc-01 与 unit-mac-01 皆 rc=0）。
        rc, _ = ssh(cand, "exit 0", timeout=12)
        if rc == 0:
            _TARGET_CACHE[hid] = cand
            return cand
    _TARGET_CACHE[hid] = None
    return None


def ssh(host: str, command: str, timeout: int = 40) -> tuple[int, str]:
    """在目标上执行命令；host == "local" 时用本机 shell（免 SSH）。

    解码口径：固定 UTF-8 + errors="replace"。远端横幅不一定是 UTF-8
    （2026-12-17 实测 home-pc-01 的 Windows SSH 横幅为 GBK 字节，首个非法字节 0xb2），
    缺 errors= 时 subprocess 以 strict 解码会抛 UnicodeDecodeError，直接中断整轮巡检；
    这里改为以替换符保留非法字节，返回码语义不受影响。
    """
    if host == "local":
        p = subprocess.run(
            ["/bin/sh", "-c", command],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
        return p.returncode, (p.stdout + p.stderr).strip()
    p = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host, command],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
    )
    return p.returncode, (p.stdout + p.stderr).strip()


def ssh_stdout(host: str, command: str, timeout: int = 40) -> tuple[int, str]:
    """同 ssh()，但只返回 stdout（stderr 丢弃）。

    detect_ts 与 serve status 的输出必须只取 stdout：远端 shell 的警告会进 stderr
    （2026-12-17 实测 unit-net-01 的 bash setlocale 警告），与 stdout 拼接后既会让
    detect_ts 把警告当成 tailscale 调用路径，也会让 serve status 的 JSON 解析失败。
    """
    if host == "local":
        p = subprocess.run(
            ["/bin/sh", "-c", command],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
        return p.returncode, (p.stdout or "").strip()
    p = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host, command],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
    )
    return p.returncode, (p.stdout or "").strip()


# 探测远端可用的 tailscale 调用方式。逐个显式尝试（不用 for 循环变量：
# 远端 macOS 是 zsh，$c 不做 word splitting，会把整个字符串当命令名）。
TS_DETECT = r"""
if /opt/homebrew/bin/tailscale --socket=/var/run/tailscale.brew.sock status --json >/dev/null 2>&1; then
  echo "/opt/homebrew/bin/tailscale --socket=/var/run/tailscale.brew.sock"; exit 0
fi
if /opt/homebrew/bin/tailscale status --json >/dev/null 2>&1; then
  echo "/opt/homebrew/bin/tailscale"; exit 0
fi
if tailscale status --json >/dev/null 2>&1; then
  echo "tailscale"; exit 0
fi
exit 1
"""

# Windows（cmd.exe）回退探测：上面的 POSIX 脚本在 cmd 上不可执行。
# 2026-12-17 实测 home-pc-01 默认 shell 为 cmd.exe、tailscale.exe 在 PATH 上可用，
# 本写法返回 0 并回显 tailscale（rc=0）；在 POSIX 主机上 where 不存在，返回非 0 不影响。
CMD_DETECT = "where tailscale >nul 2>&1 && tailscale status --json >nul 2>&1 && echo tailscale"


def detect_ts(host: str) -> str | None:
    """探测远端可用的 tailscale 调用方式；先 POSIX 写法，失败再试 cmd 兼容写法。"""
    for probe in (TS_DETECT, CMD_DETECT):
        rc, out = ssh_stdout(host, probe, timeout=60)
        if rc == 0 and out.strip():
            return out.strip().splitlines()[-1]
    return None


def serve_status(host: str, ts: str) -> dict:
    """读取远端 `serve status --json`（只取 stdout，避免 stderr 警告污染 JSON）。"""
    rc, out = ssh_stdout(host, f"{ts} serve status --json")
    if rc != 0 or not out:
        return {}
    try:
        return json.loads(out[out.index("{"):])
    except ValueError:
        return {}


def node_serves(data: dict) -> dict[str, str]:
    """节点级 serve 映射 {端口: 代理目标}（Web 段）。"""
    found = {}
    for key, handlers in (data.get("Web") or {}).items():
        if ":" not in key:
            continue
        try:
            port = int(key.rsplit(":", 1)[1])
        except ValueError:
            continue
        proxy = ((handlers.get("Handlers") or {}).get("/") or {}).get("Proxy")
        if proxy:
            found[port] = proxy
    return found


def vip_serves(data: dict) -> dict[str, str]:
    """VIP 服务映射 {svc:名称: 代理目标}（Services 段）。

    已由 `tailscale serve --service=svc:xxx` 提供的服务只出现在 Services 段，不在
    节点级 Web 段；只读 Web 会把它们误判成「需下发」，--apply 时会重复下发节点级
    serve、扩大暴露面（2026-12-17 实测 cockpit / doc-backup /
    genesis-metrics-exporter / alerts 四条均已由 VIP 提供）。
    """
    found = {}
    for name, svc in (data.get("Services") or {}).items():
        for _key, handlers in (svc.get("Web") or {}).items():
            proxy = ((handlers.get("Handlers") or {}).get("/") or {}).get("Proxy")
            if proxy:
                found[name] = proxy
                break
    return found


def http_ok(url: str, timeout: int = 12) -> bool:
    """按 URL 实测是否返回 2xx/3xx/401（401 也代表服务活着只是要认证）。

    必须绕过本机代理：Clash 对 *.ts.net 会返回 502/404，会掩盖真实结果。
    """
    p = subprocess.run(
        ["/bin/sh", "-c", f"curl --noproxy '*' -s -o /dev/null -w '%{{http_code}}' --max-time {timeout} '{url}'"],
        capture_output=True, text=True, timeout=timeout + 6,
    )
    code = (p.stdout or "000").strip()
    return code.startswith(("2", "3")) or code == "401"


def port_on_tailnet(address: str, port: int, timeout: int = 8) -> bool:
    """从本机探测目标 tailnet 端口是否可达。

    超时与异常一律视为不可达：macOS 的 `nc -z -w` 不约束连接阶段
    （2026-12-17 实测 omlx-gateway-mac04 100.106.3.109:4000 的 SYN 被丢弃，
    nc 一直挂到外层 timeout 才结束），未捕获的 subprocess.TimeoutExpired
    会直接中断整轮巡检；这里把超时/OSError 归为「不可达」，与 nc 非零退出同义。
    """
    try:
        p = subprocess.run(
            ["/bin/sh", "-c", f'nc -z -w {timeout} {address} {port}'],
            capture_output=True, text=True, timeout=timeout + 6,
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    return p.returncode == 0


def tailnet_domain() -> str:
    """本机 tailnet 的 MagicDNS 域（如 starling-lungfish.ts.net）。

    从 `tailscale status --json` 的 Self.DNSName 派生，避免硬编码；
    取不到时回退到本文件既有常量（apply 分支的节点级探测同样用它）。
    """
    cmd = _ts_cmd("status", "--json")
    if cmd is not None:
        try:
            p = subprocess.run(cmd, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=15)
            if p.returncode == 0 and p.stdout:
                dns = (json.loads(p.stdout).get("Self") or {}).get("DNSName") or ""
                dns = dns.rstrip(".")
                if "." in dns:
                    return dns.split(".", 1)[1]
        except (ValueError, subprocess.TimeoutExpired, OSError):
            pass
    return "starling-lungfish.ts.net"


def vip_probe_url(service: dict, domain: str) -> str | None:
    """按注册表 vip/vip_port/health_path 构造 VIP 探测 URL；无 vip 返回 None。"""
    vip = service.get("vip")
    if not isinstance(vip, str) or not vip:
        return None
    label = vip[4:] if vip.startswith("svc:") else vip
    if not label:
        return None
    port = service.get("vip_port") or service["local_port"]
    proto = service.get("protocol") or "http"
    return f"{proto}://{label}.{domain}:{port}{service.get('health_path', '/')}"


def is_expected_stopped(service: dict) -> bool:
    """注册表 expected=stopped：设计态停服，不探测也不下发。

    2026-12-17 实测 hawkui-fleet-standby（当时 unit-mac-04:3000，expected=stopped）后端
    并未运行，3000 端口被未登记的 Grafana 占用；工具此前不读 expected，把它显示为 PLAN，
    按字面 --apply 会把该 Grafana 暴露到 tailnet 并因 401 误报成功。
    （该条目后经属主裁定收敛：端口订正为 3001、expose=native，注册表现无
     expected=stopped 条目；本函数保留供后续停服预案条目使用。）
    """
    return str(service.get("expected") or "").strip().lower() == "stopped"


def vip_only_results(items: list[dict], domain: str, reason: str) -> list[tuple[str, str, str]]:
    """SSH 目标或 tailscale daemon 不可用时的兜底：有 vip 的条目按 VIP+health_path 验活。

    远端 SSH 不可达并不代表服务不可用——VIP 化的服务可从本机直接验活
    （2026-12-17 实测 unit-ops-02 不在 inventory/hosts.toml、~/.ssh/config 也无匹配，
    其 5 条 genesis 观测栈条目按 VIP 探测全部可达）。无 vip 的条目照旧 SKIP。
    """
    results = []
    for s in items:
        if is_expected_stopped(s):
            print(f"  [stopped] {s['name']:<26} 按设计停服（expected=stopped），不探测不下发")
            results.append((s["name"], "STOPPED", "设计态停服"))
            continue
        url = vip_probe_url(s, domain)
        if url:
            ok = http_ok(url)
            print(f"  [vip]   {s['name']:<26} VIP {url} -> {'可达' if ok else '不可达'}（{reason}，免 SSH）")
            results.append((s["name"], "VIP_OK" if ok else "VIP_FAIL", f"VIP {url}"))
        else:
            print(f"  [skip] {s['name']}: {reason}")
            results.append((s["name"], "SKIP", reason))
    return results


def main() -> int:
    ap = argparse.ArgumentParser(description="下发 Tailscale 服务注册表")
    ap.add_argument("--apply", action="store_true", help="实际下发（否则只 check）")
    ap.add_argument("--check", action="store_true", help="只比对不下发（默认行为，显式声明用）")
    ap.add_argument("--only", help="只处理指定服务名")
    args = ap.parse_args()

    cfg = tomllib.loads(REGISTRY.read_text(encoding="utf-8"))
    services = cfg.get("service", [])
    if args.only:
        services = [s for s in services if s["name"] == args.only]
        if not services:
            print(f"[FAIL] 注册表中无服务 {args.only}", file=sys.stderr)
            return 2

    global LOCAL_IPS
    LOCAL_IPS = local_ips()
    hosts = load_hosts()
    domain = tailnet_domain()
    by_host: dict[str, list[dict]] = {}
    for s in services:
        hid = s["host"]
        by_host.setdefault(hid, []).append(s)

    results = []
    for host, items in sorted(by_host.items()):
        address = items[0].get("address")
        ssh_target = resolve_target(host, hosts.get(host, {}), address)
        print(f"\n======== {host} (ssh: {ssh_target or '不可达'}) ========")
        if ssh_target is None:
            results.extend(vip_only_results(items, domain, "无可用的 SSH 目标（别名过期且本机不是它）"))
            continue
        ts = detect_ts(ssh_target)
        if ts is None:
            results.extend(vip_only_results(items, domain, "无法连接 tailscale daemon"))
            continue
        print(f"  tailscale 调用: {ts}")

        data = serve_status(ssh_target, ts)
        serves = node_serves(data)
        vips = vip_serves(data)
        for s in items:
            name, port, expose = s["name"], s["local_port"], s["expose"]
            proxy_target = s.get("serve_target") or f"http://127.0.0.1:{port}"

            if is_expected_stopped(s):
                # 设计态停服：check 不探测、apply 不下发，避免误暴露同端口上的其它服务。
                print(f"  [stopped] {name:<26} 按设计停服（expected=stopped），不探测不下发")
                results.append((name, "STOPPED", "设计态停服"))
                continue

            if expose == "none":
                print(f"  [none] {name:<28} 按策略不暴露")
                results.append((name, "NONE", "策略排除"))
                continue

            if expose == "native":
                # 口径（注册表头声明）：回环绑定 + VIP 化的服务，直连 <tailnet-ip>:<port>
                # 属无效探测（回环绑定 + ACL 双重阻断），验活一律走 VIP+health_path；
                # 无 vip 的条目才按 tailnet 直连探测。
                url = vip_probe_url(s, domain)
                if url:
                    ok = http_ok(url)
                    via = f"VIP {url}"
                else:
                    ok = port_on_tailnet(s["address"], port)
                    via = f"直连 {s['address']}:{port}"
                print(f"  [native] {name:<26} {via} -> {'可达' if ok else '不可达'}")
                results.append((name, "NATIVE_OK" if ok else "NATIVE_FAIL", via))
                continue

            # expose == serve
            vip_name = s.get("vip")
            if isinstance(vip_name, str) and vip_name and vip_name in vips:
                if vips[vip_name] == proxy_target:
                    # 已由 VIP 服务提供：不重复下发节点级 serve（--apply 同样跳过）。
                    url = vip_probe_url(s, domain)
                    ok = http_ok(url) if url else False
                    print(f"  [ok]   {name:<28} 已由 {vip_name} 提供 -> {url} {'可达' if ok else '不可达'}")
                    results.append((name, "OK" if ok else "VIP_UNVERIFIED", f"VIP {vip_name}"))
                    continue
                print(f"  [warn] {name:<28} {vip_name} 已存在但代理目标不符（远端 {vips[vip_name]} vs 期望 {proxy_target}）")

            if serves.get(port) == proxy_target:
                print(f"  [ok]   {name:<28} :{port} 已 serve")
                results.append((name, "OK", "已存在"))
                continue

            if not args.apply:
                print(f"  [plan] {name:<28} :{port} 需下发 serve")
                results.append((name, "PLAN", "待下发"))
                continue

            rc, out = ssh(ssh_target, f'{ts} serve --bg --http={port} {proxy_target}', timeout=60)
            if rc != 0:
                print(f"  [FAIL] {name:<28} :{port} 下发失败: {out[:120]}")
                results.append((name, "FAIL", out[:80]))
                continue
            # 下发成功 ≠ 生效：从本机按 MagicDNS 名实测一次，避免虚报。
            fqdn_host = f"{s.get('dns_name') or ''}"
            if not fqdn_host:
                # 用清单的 tailnet 名构造（hosts.toml 的 tailnet_name）
                fqdn_host = hosts.get(host, {}).get("tailnet_name") or host
            probe_url = f"http://{fqdn_host}.starling-lungfish.ts.net:{port}{s.get('health_path','/')}"
            ok = http_ok(probe_url)
            if ok:
                print(f"  [ok]   {name:<28} :{port} 已下发且实测可达")
                results.append((name, "APPLIED_OK", ""))
            else:
                print(f"  [warn] {name:<28} :{port} 已下发但实测不可达（可能需重启 tailscaled）")
                results.append((name, "APPLIED_UNVERIFIED", "下发成功但访问失败"))

    # 汇总
    print("\n──────── 汇总 ────────")
    from collections import Counter
    c = Counter(r[1] for r in results)
    for k, v in sorted(c.items()):
        print(f"  {k:<14} {v}")
    fails = sum(v for k, v in c.items() if "FAIL" in k)
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
