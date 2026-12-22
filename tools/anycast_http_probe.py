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
"""
from __future__ import annotations

import argparse
import json
import os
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
TAILSCALE_BIN = "/opt/homebrew/bin/tailscale"
TAILNET_DOMAIN = "starling-lungfish.ts.net"
ALERT_HOST = "fleet-anycast"
ALERT_CHECK = "anycast-http-blackhole"
TIMEOUT = 8.0
RETRIES = 2  # 首次失败后额外重试次数


def _notify_import():
    sys.path.insert(0, str(REPO / "tools"))
    import notify  # noqa: PLC0415
    return notify


class RegistryError(RuntimeError):
    """registry 不可解析/不可用——巡检失去真源，属异常，不可静默放行。"""


def expected_vips() -> dict[str, int]:
    """从 registry 读 {svc:name -> vip_port}，排除 expected=stopped。

    解析失败/文件缺失/tomllib 不可用一律抛 RegistryError：
    巡检失去真源时静默跳过（旧行为）会让配置损坏无人知晓
    （2026-12-22 实测 registry 出现重复键 protocol=... 导致解析失败，
    旧脚本会打印 [skip] 后退出 0，巡检实际失效）。
    """
    if tomllib is None:
        raise RegistryError("无 tomllib/tomli，无法解析 registry")
    if not REGISTRY.exists():
        raise RegistryError(f"registry 不存在: {REGISTRY}")
    try:
        cfg = tomllib.loads(REGISTRY.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - TOMLDecodeError 等
        raise RegistryError(f"registry 解析失败: {exc}") from exc
    out: dict[str, int] = {}
    for s in cfg.get("service", []):
        name = s.get("vip")
        if not name or s.get("expected") == "stopped":
            continue
        out[name] = int(s.get("vip_port") or 80)
    return out


def resolve_vip_ip(name: str) -> str | None:
    """DNS 解析服务 VIP 的 IPv4（100.x），不依赖控制面 API key。"""
    fqdn = f"{name.removeprefix('svc:')}.{TAILNET_DOMAIN}"
    try:
        infos = socket.getaddrinfo(fqdn, None, proto=socket.IPPROTO_TCP)
        for info in infos:
            ip = info[4][0]
            if ip.startswith("100."):
                return ip
    except OSError:
        pass
    return None


def probe_http(url: str) -> tuple[bool, int | str]:
    """返回 (alive, http_code_or_error)。任何 HTTP 状态=alive，000/超时=dead。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    last: int | str = "unreachable"
    for attempt in range(RETRIES + 1):
        try:
            with opener.open(url, timeout=TIMEOUT) as resp:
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


def main() -> int:
    ap = argparse.ArgumentParser(description="anycast/HTTP 健康巡检 + 告警")
    ap.add_argument("--check", action="store_true", help="只探测不告警")
    ap.add_argument("--only", default="", help="只探名字含此串的 VIP")
    ap.add_argument("--verbose", action="store_true", help="打印每个 VIP 的 pong from")
    args = ap.parse_args()

    try:
        vips = expected_vips()
    except RegistryError as exc:
        # 真源损坏 ⇒ 巡检失效，必须告警而非静默放行。
        print(f"[UNUSABLE] {exc}", file=sys.stderr)
        if not args.check:
            try:
                notify = _notify_import()
                notify.send(ALERT_HOST, "anycast-registry-broken", "crit", str(exc))
            except Exception as nexc:  # noqa: BLE001
                print(f"[warn] 告警发送失败: {nexc}", file=sys.stderr)
        return 2
    if args.only:
        vips = {k: v for k, v in vips.items() if args.only in k}
    if not vips:
        print("[skip] registry 无匹配 VIP", file=sys.stderr)
        return 0

    results = []
    dead: list[str] = []
    for name, port in sorted(vips.items()):
        ip = resolve_vip_ip(name)
        if not ip:
            alive, code = False, "dns-fail"
        else:
            scheme = "https" if port == 443 else "http"
            alive, code = probe_http(f"{scheme}://{ip}:{port}/")
        pf = pong_from(ip) if (ip and (args.verbose or not alive)) else ""
        results.append({
            "name": name, "ip": ip, "port": port,
            "alive": alive, "http": code, "pong_from": pf,
        })
        if not alive:
            dead.append(name)

    print(json.dumps(results, ensure_ascii=False, indent=2))

    if not args.check:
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

    if dead:
        print(f"[FAIL] {len(dead)} 个 VIP 无响应: {', '.join(dead)}", file=sys.stderr)
        return 1
    print(f"[ok] {len(results)} 个 VIP 全部有响应", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
