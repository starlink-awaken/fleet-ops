#!/opt/homebrew/bin/python3.13
# /// script
# requires-python = ">=3.11"
# ///
"""anycast/HTTP 健康巡检 —— 探测所有 Tailscale Service VIP 的 HTTP 可达性，
000 / 超时 / 连接拒绝判为疑似 anycast 黑洞，经 notify 告警；恢复时 resolve。

## 为什么需要它（2026-12-21 血的教训）
第二批迁移时 genesis-metrics-exporter 的 anycast 长期路由到旧节点 unit-mac-04，
但 VIP 仍 200（旧后端也健康，双活无故障）——现有 vip_guard/serve_guard 只核对
本机 serve 配置存在与否，**不探测对外 HTTP 可达性**，因此黑洞静默存在多轮无人发现。
本脚本补齐这一半：从 registry 权威定义读所有 VIP，按真实端口探 HTTP，
异常（000/超时）发告警到 /v1/alerts，恢复后 resolve。

## 判据（与 vip_health.py 一致的观测纪律）
- 端口来自 registry 的 vip_port，不假设 80（genesis-* 用 3000/9090/9100/9093/3100/9099）。
- 任何 HTTP 状态（200/401/403/404/421/302）都算 alive（服务在应答）。
- 只有 000 / 超时 / 连接拒绝（URLError/socket 层）算 dead。
- 单次失败不即判死：重试 2 次（VPN 隧道瞬时抖动常见，避免假阳性告警）。
- `tailscale ping <VIP IP>` 的 pong from 仅作诊断信息附在告警里，**不作判据**
  ——死节点 expire 后 pong from 可能仍显示旧名（记忆补充十四）。

## 用法
    python3 tools/anycast_http_probe.py                # 巡检 + 告警，JSON 输出
    python3 tools/anycast_http_probe.py --check        # 只探测不告警（退出码 0 全绿 / 1 有 dead）
    python3 tools/anycast_http_probe.py --only metrics # 只探名字含 metrics 的 VIP
    python3 tools/anycast_http_probe.py --verbose      # 额外打印每个 VIP 的 pong from

## 本机自愈（--self-heal-local）
清除"本机 advertise、但 registry 期望 host 不是本机"的陈旧 svc serve——
2026-12-21 unit-mac-04 遗留 genesis-metrics-exporter serve 即此类黑洞。
默认 dry-run 只出计划；**--apply 才真清**（生产变更，须授权，且 --check 下禁用）。
真源损坏（registry / serve status / 本机 IP 任一不可读）一律 fail-closed 退出 2，不动生产。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # 3.9/3.10 回退
    try:
        import tomli as tomllib  # type: ignore
    except ModuleNotFoundError:
        tomllib = None  # type: ignore

REPO = Path(__file__).resolve().parent.parent
REGISTRY = REPO / "config" / "tailscale-service-registry.toml"
DERP_MAP = REPO / "config" / "derp_map.toml"
VIP_MAP = REPO / "config" / "vip_ip_map.json"
# ⚠ 2026-12-22 §0.91 同源: 不再硬编码 /opt/homebrew/bin/tailscale。Mac 上 CLI 在
#   Homebrew, 但部署到别的节点/容器时该路径可能不存在(缺 CLI 时 pong_from 返回空,
#   且 ip/serve 分支也会静默失败)。统一走 tailscale_runtime 解析 bin+socket。
try:  # 同目录导入(tools/ 作为脚本目录时)
    from tailscale_runtime import resolve_tailscale_bin as _resolve_ts_bin  # type: ignore[import-not-found]
except ModuleNotFoundError:
    try:
        from tools.tailscale_runtime import resolve_tailscale_bin as _resolve_ts_bin  # type: ignore[import-not-found]
    except ModuleNotFoundError:
        def _resolve_ts_bin() -> str:  # type: ignore[misc]
            return "/opt/homebrew/bin/tailscale"


def _tailscale_bin() -> str:
    try:
        return _resolve_ts_bin()
    except FileNotFoundError:
        return "/opt/homebrew/bin/tailscale"


TAILSCALE_BIN = _tailscale_bin()
TAILNET_DOMAIN = "starling-lungfish.ts.net"
ALERT_HOST = "fleet-anycast"
# 2026-12-23: 告警键按节点隔离。旧版所有节点共用 fleet-anycast/anycast-http-blackhole，
# 任一节点 resolve 会覆盖另一节点的 firing（尤其 --skip-vip-probe 部署前的假阳性长跑）。
NODE_TAG = re.sub(r"[^a-z0-9-]", "-", socket.gethostname().split(".")[0].lower()).strip("-")[:40] or "unknown"
ALERT_CHECK = f"anycast-http-blackhole-{NODE_TAG}"
PROXY_ALERT_CHECK = f"anycast-proxy-whitelist-broken-{NODE_TAG}"
REGISTRY_ALERT_CHECK = f"anycast-registry-broken-{NODE_TAG}"
DRIFT_ALERT_CHECK = f"anycast-policy-drift-{NODE_TAG}"
ACL_SNAPSHOT_DIR = REPO / "config"
TIMEOUT = 8.0
RETRIES = 2  # 首次失败后额外重试次数


def _notify_import():
    sys.path.insert(0, str(REPO / "tools"))
    import notify  # noqa: PLC0415
    return notify


class RegistryError(RuntimeError):
    """registry 不可解析/不可用——巡检失去真源，属异常，不可静默放行。"""


class ServeStatusError(RuntimeError):
    """本机 serve status 不可读/不可解析——自愈失去依据，fail-closed。"""


def _load_registry() -> dict:
    """唯一真源解析入口；任何异常一律抛 RegistryError，绝不静默跳过。"""
    if tomllib is None:
        raise RegistryError("无 tomllib/tomli，无法解析 registry")
    if not REGISTRY.exists():
        raise RegistryError(f"registry 不存在: {REGISTRY}")
    try:
        return tomllib.loads(REGISTRY.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - TOMLDecodeError 等
        raise RegistryError(f"registry 解析失败: {exc}") from exc


def expected_vips() -> dict[str, int]:
    """从 registry 读 {svc:name -> vip_port}，排除 expected=stopped。"""
    out: dict[str, int] = {}
    for s in _load_registry().get("service", []):
        name = s.get("vip")
        if not name or s.get("expected") == "stopped":
            continue
        out[name] = int(s.get("vip_port") or 80)
    return out


def expected_health_paths() -> dict[str, str]:
    """从 registry 读 {vip: health_path}，供 HTTP 探测使用真实健康路径而非根路径。"""
    out: dict[str, str] = {}
    for s in _load_registry().get("service", []):
        name = s.get("vip")
        if not name or s.get("expected") == "stopped":
            continue
        out[name] = str(s.get("health_path") or "/")
    return out


def expected_probe_timeouts() -> dict[str, float]:
    """从 registry 读 {vip: probe_timeout_s}，仅已知慢隧道服务放宽（与 ops_console 同口径）。"""
    out: dict[str, float] = {}
    for s in _load_registry().get("service", []):
        name = s.get("vip")
        if not name or s.get("expected") == "stopped":
            continue
        svc_to = s.get("probe_timeout_s")
        try:
            svc_to = float(svc_to) if svc_to is not None else None
        except (TypeError, ValueError):
            svc_to = None
        if svc_to and svc_to > 0:
            out[name] = svc_to
    return out


def expected_services() -> dict[str, dict]:
    """从 registry 读 {svc:name -> {host, address, port}}，供本机自愈比对。"""
    out: dict[str, dict] = {}
    for s in _load_registry().get("service", []):
        name = s.get("vip")
        if not name or s.get("expected") == "stopped":
            continue
        out[name] = {
            "host": s.get("host", ""),
            "address": s.get("address", ""),
            "port": int(s.get("vip_port") or 80),
            "note": str(s.get("note", "")),
        }
    return out


def expected_derp_endpoints() -> list[tuple[str, int]]:
    """从 derp_map.toml 读自建 DERP 端点（ipv4 优先，hostname 兜底），供代理白名单探测。"""
    if not DERP_MAP.exists():
        raise RegistryError(f"derp_map 不存在: {DERP_MAP}")
    if tomllib is None:
        raise RegistryError("无 tomllib/tomli，无法解析 derp_map")
    try:
        cfg = tomllib.loads(DERP_MAP.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise RegistryError(f"derp_map 解析失败: {exc}") from exc
    seen: set[tuple[str, int]] = set()
    out: list[tuple[str, int]] = []
    for r in cfg.get("region", []):
        host = r.get("ipv4") or r.get("hostname")
        if not host:
            continue
        ep = (str(host), int(r.get("port") or 443))
        if ep not in seen:
            seen.add(ep)
            out.append(ep)
    return out


def proxy_whitelist_check(proxy_addr: str) -> dict:
    """对本机 tailscaled 的 CONNECT 代理逐端点探测，403 即白名单漂移。

    2026-12-22 根因：代理白名单缺自建 DERP IP ⇒ CONNECT 返回 403 ⇒ tailscaled
    PollNetMap 超时、控制面掉线，而 VIP HTTP 仍全 200，巡检静默数小时。
    """
    host, sep, port_s = proxy_addr.rpartition(":")
    if not sep or not port_s.isdigit():
        raise RegistryError(f"非法代理地址 {proxy_addr!r}，需 host:port")
    endpoints = expected_derp_endpoints()
    results = []
    for target, tport in endpoints:
        status = "no-response"
        try:
            s = socket.create_connection((host, int(port_s)), timeout=5)
            s.sendall(f"CONNECT {target}:{tport} HTTP/1.1\r\nHost: {target}:{tport}\r\n\r\n".encode())
            s.settimeout(5)
            line = s.recv(200).decode(errors="replace").splitlines()
            status = line[0] if line else "no-response"
            s.close()
        except Exception as exc:  # noqa: BLE001
            status = f"ERROR:{type(exc).__name__}"
        results.append({"target": f"{target}:{tport}", "status": status})
    forbidden = [r for r in results if "403" in r["status"]]
    return {"proxy": proxy_addr, "results": results, "forbidden": forbidden}


def latest_acl_snapshot() -> Path | None:
    """取 config/tailscale-acl-applied-*.json 中 mtime 最新的一份（只读，不持有 API key）。"""
    snaps = sorted(ACL_SNAPSHOT_DIR.glob("tailscale-acl-applied-*.json"),
                   key=lambda p: p.stat().st_mtime, reverse=True)
    return snaps[0] if snaps else None


def policy_drift_check(vips: dict[str, int]) -> dict:
    """只读对照最新 ACL 快照的 autoApprovers.services 与 registry VIP 清单。

    局限：巡检不持有控制面 API key，故 tag 级匹配须由属主侧核验；本检查抓
    「registry 有服务但快照 autoApprovers 缺失」这一类漂移（2026-12-23 新增）。
    """
    snap = latest_acl_snapshot()
    if snap is None:
        return {"snapshot": None, "missing_autoapprovers": []}
    try:
        cfg = json.loads(snap.read_text(encoding="utf-8"))
        approved = (cfg.get("autoApprovers") or {}).get("services") or {}
    except Exception:  # noqa: BLE001 - 快照损坏不阻断主巡检
        return {"snapshot": snap.name, "missing_autoapprovers": [], "error": "snapshot-unreadable"}
    return {
        "snapshot": snap.name,
        "missing_autoapprovers": sorted(name for name in vips if name not in approved),
    }


def resolve_vip_ip(name: str) -> str | None:
    """DNS 解析服务 VIP 的 IPv4（100.x），不依赖控制面 API key。"""
    fqdn = f"{name.removeprefix('svc:')}.{TAILNET_DOMAIN}"
    try:
        infos = socket.getaddrinfo(fqdn, None, proto=socket.IPPROTO_TCP)
        for info in infos:
            ip = str(info[4][0])
            if ip.startswith("100."):
                return ip
    except OSError:
        pass
    # 单位网节点 systemd-resolved 未注入 tailnet DNS，getaddrinfo 一律 gaierror；
    # 只认 DNS 会把 20 个 VIP 全误判 dead（实测 VIP HTTP 200）。静态映射作回退。
    try:
        if VIP_MAP.exists():
            mapping = json.loads(VIP_MAP.read_text(encoding="utf-8"))
            ip = mapping.get(name)
            if ip and str(ip).startswith("100."):
                return str(ip)
    except Exception:  # noqa: BLE001 - 映射损坏不阻断 DNS 已成功的路径
        pass
    return None


def probe_http(url: str, host_header: str = "", timeout: float | None = None) -> tuple[bool, int | str]:
    """返回 (alive, http_code_or_error)。任何 HTTP 状态=alive，000/超时=dead。

    通过裸 VIP IP 探测时须传 host_header（FQDN），否则校验 Host 的后端
    （如 world-observatory --allow-host）会返回 421。timeout 缺省走全局 TIMEOUT。
    """
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, headers={"Host": host_header} if host_header else {})
    to = TIMEOUT if timeout is None else timeout
    last: int | str = "unreachable"
    for attempt in range(RETRIES + 1):
        try:
            with opener.open(req, timeout=to) as resp:
                return True, resp.status
        except urllib.error.HTTPError as exc:
            # 401/403/404/421/302 都说明服务在应答 ⇒ alive
            return True, exc.code
        except Exception as exc:  # noqa: BLE001 - URLError/socket.timeout 等一律视为传输失败
            last = type(exc).__name__
            if attempt < RETRIES:
                time.sleep(1.0)
                continue
    return False, last


def pong_from(ip: str) -> str:
    """诊断用：tailscale ping 看 anycast 当前赢家，不作健康判据。"""
    if not Path(TAILSCALE_BIN).exists():
        return ""
    try:
        p = subprocess.run(
            [TAILSCALE_BIN, "ping", "--c=1", "--timeout=2s", ip],
            capture_output=True, text=True, timeout=8,
        )
        for line in p.stdout.splitlines():
            if "pong from" in line:
                return line.split("pong from", 1)[1].strip().split()[0]
    except Exception:  # noqa: BLE001
        pass
    return ""


# 可用 socket 前缀，由 local_advertised_services() 探测后缓存；clear 复用同一 socket。
TS_PREFIX: list[str] = []


def _ts_socket_prefix() -> list[list[str]]:
    """CLI 前缀候选: 先解析出的真 socket, 再兜底候选(含 CLI 默认)。

    每项是一个 [--socket=...] 参数列表; [] 表示用 CLI 自己的默认 socket。
    """
    prefixes: list[list[str]] = []
    try:
        from tailscale_runtime import resolve_tailscale_socket as _rss  # type: ignore[import-not-found]
    except ModuleNotFoundError:
        try:
            from tools.tailscale_runtime import resolve_tailscale_socket as _rss  # type: ignore[import-not-found]
        except ModuleNotFoundError:
            _rss = None  # type: ignore[assignment]
    if _rss is not None:
        try:
            sock = _rss()
        except Exception:  # noqa: BLE001
            sock = None
        if sock:
            prefixes.append([f"--socket={sock}"])
    prefixes.append([])
    for sock in ("/var/run/tailscale.brew.sock", "/var/run/tailscaled.socket"):
        prefixes.append([f"--socket={sock}"])
    # 去重且保持顺序（解析出的真 socket 常与兜底候选重复）
    unique: list[list[str]] = []
    for p in prefixes:
        if p not in unique:
            unique.append(p)
    return unique


def local_tailnet_ip() -> str | None:
    """读本机 tailnet IPv4（100.x）；读不到即拒绝自愈。"""
    for extra in _ts_socket_prefix():
        try:
            p = subprocess.run([TAILSCALE_BIN, *extra, "ip", "-4"],
                               capture_output=True, text=True, timeout=10)
        except Exception:  # noqa: BLE001
            continue
        for line in p.stdout.split():
            if line.startswith("100."):
                return line
    return None


def local_advertised_services() -> dict:
    """读本机 `tailscale serve status --json` 的 Services 字段。

    实测结构（unit-mac-04）：{"TCP":..., "Web":..., "Services": {"svc:name": {...}}}。
    解析失败/无可用 socket 一律抛 ServeStatusError，fail-closed，绝不据此清生产服务。
    """
    global TS_PREFIX
    last = ""
    for extra in _ts_socket_prefix():
        try:
            p = subprocess.run([TAILSCALE_BIN, *extra, "serve", "status", "--json"],
                               capture_output=True, text=True, timeout=15)
        except Exception as exc:  # noqa: BLE001
            last = f"{type(exc).__name__}: {exc}"
            continue
        if p.returncode == 0 and p.stdout.strip().startswith("{"):
            try:
                data = json.loads(p.stdout)
            except Exception as exc:  # noqa: BLE001
                raise ServeStatusError(f"serve status JSON 解析失败: {exc}") from exc
            TS_PREFIX = [TAILSCALE_BIN, *extra]
            return data.get("Services") or {}
        last = (p.stderr or p.stdout or "").strip()[:200]
    raise ServeStatusError(f"无法读取本机 serve status: {last}")


# note 含这些词说明本机是有意的代理/备用/双活节点，地址不匹配不等于遗留漂移，
# 严禁按 address 比对误清（2026-12-22 doc-backup 隧道代理即此类）。
PROTECTED_NOTE_WORDS = ("隧道", "代理", "standby", "备用", "双活", "镜像", "回退", "rollback", "可回滚")


def self_heal_local(apply: bool, only: str = "") -> dict:
    """本机自愈：只清"本机 advertise、但 registry 期望 host 不是本机"的 serve。

    安全边界（缺一不可）：
    - registry 损坏 ⇒ fail-closed（expected_services 抛 RegistryError），不动生产；
    - serve status 不可读/不可解析 ⇒ 抛 ServeStatusError，不动生产；
    - 无法确定本机 tailnet IP ⇒ 不动生产；
    - registry 未登记的服务 ⇒ 跳过，不碰他轨新服务；
    - note 含代理/备用/双活等保护词 ⇒ 跳过，避免误清有意代理节点；
    - --only 可把自愈限制到单个服务，降低一次清多个的风险；
    - 默认 dry-run，仅 --apply 才执行 clear，且清后逐一复测 VIP。
    """
    expected = expected_services()
    my_ip = local_tailnet_ip()
    advertised = local_advertised_services()
    stale: list[dict] = []
    skipped_unregistered: list[str] = []
    skipped_protected: list[dict] = []
    for name in sorted(advertised):
        if only and only not in name:
            continue
        meta = expected.get(name)
        if not meta:
            skipped_unregistered.append(name)
            continue
        if not my_ip:
            raise ServeStatusError("无法确定本机 tailnet IP，拒绝自愈")
        if meta["address"] and meta["address"] != my_ip:
            hit = [w for w in PROTECTED_NOTE_WORDS if w in meta["note"]]
            if hit:
                skipped_protected.append({"service": name, "reason": "note 含保护词", "words": hit})
                continue
            stale.append({
                "service": name,
                "expected_host": meta["host"],
                "expected_address": meta["address"],
                "my_ip": my_ip,
            })
    # 2026-12-23: serve Proxy 指向本机 tailnet IP 会形成 tailscaled hairpin 超时
    # （svc:omlx-studio-01 实测），应走 127.0.0.1。
    hairpin_risks: list[dict] = []
    if my_ip:
        for name in sorted(advertised):
            web = (advertised.get(name) or {}).get("Web") or {}
            for cfg in web.values():
                for handler in (cfg.get("Handlers") or {}).values():
                    proxy = str((handler or {}).get("Proxy") or "")
                    if proxy.startswith("http") and my_ip in proxy:
                        hairpin_risks.append({"service": name, "proxy": proxy, "my_ip": my_ip})

    plan: dict = {
        "my_ip": my_ip,
        "advertised": sorted(advertised),
        "stale": stale,
        "skipped_unregistered": skipped_unregistered,
        "skipped_protected": skipped_protected,
        "hairpin_risks": hairpin_risks,
        "applied": [],
        "results": [],
    }
    if not apply:
        return plan
    for item in stale:
        name = item["service"]
        try:
            p = subprocess.run([*TS_PREFIX, "serve", "clear", name],
                               capture_output=True, text=True, timeout=20)
            item["clear_rc"] = p.returncode
            item["clear_out"] = (p.stdout or p.stderr).strip()[:300]
            plan["applied"].append(name)
        except Exception as exc:  # noqa: BLE001
            item["clear_rc"] = -1
            item["clear_out"] = f"{type(exc).__name__}: {exc}"
        ip = resolve_vip_ip(name)
        if ip:
            alive, code = probe_http(f"http://{ip}:{expected[name]['port']}/")
            plan["results"].append({"service": name, "alive_after": alive, "http_after": code})
    return plan


def main() -> int:
    ap = argparse.ArgumentParser(description="anycast/HTTP 健康巡检 + 告警")
    ap.add_argument("--check", action="store_true", help="只探测不告警")
    ap.add_argument("--only", default="", help="只探名字含此串的 VIP")
    ap.add_argument("--verbose", action="store_true", help="打印每个 VIP 的 pong from")
    ap.add_argument("--proxy-check", default="", metavar="HOST:PORT",
                    help="探测 tailscaled 的 CONNECT 代理白名单，403 即 crit 告警（单位网节点用）")
    ap.add_argument("--self-heal-local", action="store_true",
                    help="本机自愈：清本机 advertise 但 registry 期望非本机的 serve（默认 dry-run）")
    ap.add_argument("--apply", action="store_true",
                    help="与 --self-heal-local 配合才真正清除（生产变更，须授权；--check 下禁用）")
    ap.add_argument("--skip-vip-probe", action="store_true",
                    help="跳过全量 VIP HTTP 探测，仅做 proxy 白名单/本机自愈（供 ACL 未放行业务 VIP 的节点使用）")
    args = ap.parse_args()

    if args.apply and (not args.self_heal_local or args.check):
        print("[ERROR] --apply 仅在 --self-heal-local 且非 --check 时可用", file=sys.stderr)
        return 2

    try:
        _load_registry()  # 真源损坏一律 fail-closed，skip 模式同样适用
        vips = {} if args.skip_vip_probe else expected_vips()
    except RegistryError as exc:
        # 真源损坏 ⇒ 巡检失效，必须告警而非静默放行。
        print(f"[UNUSABLE] {exc}", file=sys.stderr)
        if not args.check:
            try:
                notify = _notify_import()
                notify.send(ALERT_HOST, REGISTRY_ALERT_CHECK, "crit", str(exc))
            except Exception as nexc:  # noqa: BLE001
                print(f"[warn] 告警发送失败: {nexc}", file=sys.stderr)
        return 2
    if args.only:
        vips = {k: v for k, v in vips.items() if args.only in k}
    if not vips and not args.skip_vip_probe:
        print("[skip] registry 无匹配 VIP", file=sys.stderr)
        return 0

    results = []
    dead: list[str] = []
    health_paths = expected_health_paths()
    timeouts = expected_probe_timeouts()
    for name, port in sorted(vips.items()):
        ip = resolve_vip_ip(name)
        fqdn = f"{name.removeprefix('svc:')}.{TAILNET_DOMAIN}"
        hp = health_paths.get(name, "/")
        to = timeouts.get(name)
        if not ip:
            alive, code = False, "dns-fail"
        elif port == 443:
            alive, code = probe_http(f"https://{fqdn}{hp}", timeout=to)
        else:
            host_header = fqdn if port == 80 else f"{fqdn}:{port}"
            alive, code = probe_http(f"http://{ip}:{port}{hp}", host_header=host_header, timeout=to)
        pf = pong_from(ip) if (ip and (args.verbose or not alive)) else ""
        results.append({
            "name": name, "ip": ip, "port": port,
            "alive": alive, "http": code, "pong_from": pf,
        })
        if not alive:
            dead.append(name)

    print(json.dumps(results, ensure_ascii=False, indent=2))

    proxy_bad = False
    if args.proxy_check:
        try:
            proxy_result = proxy_whitelist_check(args.proxy_check)
        except RegistryError as exc:
            print(f"[UNUSABLE] 代理白名单探测不可用: {exc}", file=sys.stderr)
            return 2
        proxy_bad = bool(proxy_result["forbidden"])
        print(json.dumps({"proxy_check": proxy_result}, ensure_ascii=False, indent=2))
        if not args.check:
            try:
                notify = _notify_import()
                if proxy_bad:
                    msg = (f"CONNECT 代理 {args.proxy_check} 对 "
                           f"{', '.join(r['target'] for r in proxy_result['forbidden'])} 返回 403，"
                           f"白名单漂移会让 tailscaled 控制面掉线")
                    notify.send(ALERT_HOST, PROXY_ALERT_CHECK, "crit", msg)
                else:
                    notify.resolve(ALERT_HOST, PROXY_ALERT_CHECK)
            except Exception as exc:  # noqa: BLE001
                print(f"[warn] 代理白名单告警发送失败: {exc}", file=sys.stderr)

    hairpin_risks: list[dict] = []
    if args.self_heal_local:
        try:
            plan = self_heal_local(apply=args.apply, only=args.only)
        except (RegistryError, ServeStatusError) as exc:
            print(f"[UNUSABLE] 本机自愈不可用: {exc}", file=sys.stderr)
            return 2
        hairpin_risks = plan.get("hairpin_risks") or []
        print(json.dumps({"self_heal": plan}, ensure_ascii=False, indent=2))

    # 策略/代理目标漂移：只读 ACL 快照对比 + serve Proxy hairpin 检测（2026-12-23）
    drift = policy_drift_check(vips)
    drift_items = list(drift["missing_autoapprovers"]) + [f"hairpin:{r['service']}" for r in hairpin_risks]
    if drift_items or drift.get("error"):
        print(json.dumps({"policy_drift": drift, "drift_items": drift_items}, ensure_ascii=False, indent=2))
    if not args.check:
        try:
            notify = _notify_import()
            if drift_items:
                notify.send(ALERT_HOST, DRIFT_ALERT_CHECK, "warn",
                            f"策略/代理漂移: {', '.join(drift_items)}（快照 {drift['snapshot']}）")
            else:
                notify.resolve(ALERT_HOST, DRIFT_ALERT_CHECK)
        except Exception as exc:  # noqa: BLE001 - 告警失败不影响巡检结论
            print(f"[warn] 策略漂移告警发送失败: {exc}", file=sys.stderr)

    if not args.check and not args.skip_vip_probe:
        try:
            notify = _notify_import()
            if dead:
                names = ", ".join(dead)
                msg = (f"{len(dead)} 个 VIP HTTP 探测失败（000/超时）: {names}；"
                       f"疑似 anycast 黑洞，检查 tailscale ping pong from + 旧节点 serve")
                notify.send(ALERT_HOST, ALERT_CHECK, "warn", msg)
            else:
                notify.resolve(ALERT_HOST, ALERT_CHECK)
        except Exception as exc:  # noqa: BLE001 - 告警失败不影响巡检结论
            print(f"[warn] 告警发送失败（不影响巡检）: {exc}", file=sys.stderr)

    if dead or proxy_bad:
        if dead:
            print(f"[FAIL] {len(dead)} 个 VIP 无响应: {', '.join(dead)}", file=sys.stderr)
        if proxy_bad:
            print("[FAIL] CONNECT 代理白名单漂移（403），tailscaled 控制面有掉线风险", file=sys.stderr)
        return 1
    if args.skip_vip_probe:
        print("[ok] 跳过全量 VIP 探测（仅代理白名单/本机自愈）", file=sys.stderr)
    else:
        print(f"[ok] {len(results)} 个 VIP 全部有响应", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
