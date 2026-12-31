#!/usr/bin/env python3
"""Virtual Service（VIP）自愈 —— 补上 serve_guard 不覆盖的那一半。

## 为什么需要它（2026-12-12 实测三次丢失）

`serve_guard.py` 只核对 **普通 serve**（JSON 的 `Web`/`TCP` 段），
完全不看 **VIP**（`Services` 段）。而 VIP 同样会静默丢失：

```
观察到的三次：
  1) 18636 的普通 serve 条目丢失 -> 网关 /services 504
  2) 18637 的普通 serve 条目丢失 -> 网关 / 500... 实为 504
  3) **三个 VIP 全部丢失**（Services=0）-> ops-console / hawkui-fleet /
     world-observatory 全 000，而控制面服务定义仍在
```

丢失是**静默的**：本机 `tailscale serve status` 仍显示普通 serve 正常，
只有查 `--json` 的 `Services` 键才发现 VIP 没了。

## 它做什么

1. 从注册表读**声明了 VIP 的服务**（`vip` 字段，见下）
2. 读 `serve status --json` 的 `Services`
3. 缺失或不一致 ⇒ 重新广告（`serve --service=svc:<name> --bg --http=<port>`）

## 注册表扩展（本工具引入的字段）

在 `[[service]]` 里加：

```toml
vip = "svc:ops-console"    # VIP 服务名（全名，svc: 前缀）
vip_port = 80              # VIP 端口，默认 80
```

## 为什么不用 `serve --service=... off`
实测返回 `error: failed to remove web serve: handler does not exist`
（serve 对 svc 的实现缺陷）。撤除请用 `tools/vip-retire.sh`（走控制面）。

## 用法
    python3 tools/vip_guard.py --check      # 只检查
    python3 tools/vip_guard.py              # 检查并修复
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:
    try:
        import tomli as tomllib  # type: ignore
    except ModuleNotFoundError:
        tomllib = None  # type: ignore

REPO = Path(__file__).resolve().parent.parent
REGISTRY = REPO / "config" / "tailscale-service-registry.toml"
TS_CANDIDATES = [
    "/opt/homebrew/bin/tailscale",
    "/usr/local/bin/tailscale",
    "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
    "tailscale",
]
SOCKET_CANDIDATES = [
    os.environ.get("TAILSCALE_SOCKET"),
    "/var/run/tailscale.brew.sock",
    "/var/run/tailscaled.socket",
]


def resolve_ts() -> tuple[str | None, str | None]:
    for c in TS_CANDIDATES:
        p = c if c.startswith("/") else None
        if p and os.path.exists(p):
            return p, None
        if p is None:
            from shutil import which
            w = which(c)
            if w:
                return w, None
    return None, "找不到 tailscale CLI"


def resolve_socket() -> str | None:
    for s in SOCKET_CANDIDATES:
        if s and os.path.exists(s):
            return s
    return None


def ts(tsbin: str, sock: str | None, *args: str) -> tuple[int, str, str]:
    cmd = [tsbin] + ([f"--socket={sock}"] if sock else []) + list(args)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=40,
                           errors="replace")
        return p.returncode, p.stdout, p.stderr
    except Exception as exc:
        return 1, "", str(exc)


def local_tailnet_ip(tsbin: str, sock: str | None) -> str | None:
    rc, out, _err = ts(tsbin, sock, "ip", "-4")
    if rc != 0:
        return None
    for line in out.splitlines():
        candidate = line.strip()
        if candidate:
            return candidate
    return None


def expected_vips(my_ip: str | None = None) -> dict[str, int]:
    """从注册表读本机地址声明的 VIP：{svc:name -> 端口}。"""
    if tomllib is None or not REGISTRY.exists():
        return {}
    try:
        cfg = tomllib.loads(REGISTRY.read_text(encoding="utf-8"))
    except Exception:
        return {}
    out: dict[str, int] = {}
    for s in cfg.get("service", []):
        name = s.get("vip")
        if not name:
            continue
        # expected=stopped：登记但不应发布（接管演练预案等），不计入 VIP 期望；
        # 否则 vip_guard 的修复流程会把它重新 advertise 到 tailnet（2026-12-17 发现）。
        if s.get("expected") == "stopped":
            continue
        if my_ip and s.get("address") and s.get("address") != my_ip:
            continue
        out[name] = int(s.get("vip_port") or 80)
    return out


def actual_vips(tsbin: str, sock: str | None) -> dict[str, list[int]]:
    rc, out, err = ts(tsbin, sock, "serve", "status", "--json")
    if rc != 0:
        print(f"[warn] 读 serve 状态失败: {err.strip()[:160]}", file=sys.stderr)
        return {}
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return {}
    found: dict[str, list[int]] = {}
    for name, cfg in (data.get("Services") or {}).items():
        ports = []
        for k in (cfg.get("TCP") or {}):
            try:
                ports.append(int(k))
            except (TypeError, ValueError):
                continue
        found[name] = sorted(ports)
    return found


def network_vips(tsbin: str, sock: str | None) -> dict[str, list[int]]:
    """读取当前网络图中的 Service VIP，避免把远端已发布的 VIP 判成缺失。

    `serve status` 只描述本机节点级配置。控制面网络图的 `Self.CapMap` 才包含
    当前节点可见的 Service VIP。两者必须分开读取，再合并成观察结果，不能为了
    修复本机声明而重复发布一个已经存在的远端服务。
    """
    rc, out, err = ts(tsbin, sock, "status", "--json")
    if rc != 0:
        print(f"[warn] 读网络图失败: {err.strip()[:160]}", file=sys.stderr)
        return {}
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return {}
    capmap = ((data.get("Self") or {}).get("CapMap") or {})
    # Tailscale 当前返回的是扁平的 `services/<name>` 键。兼容早期
    # 试验格式的嵌套 `services` 映射，避免把已发布的远端 VIP 判成缺失。
    services = capmap.get("services") if isinstance(capmap.get("services"), dict) else capmap
    found: dict[str, list[int]] = {}
    if not isinstance(services, dict):
        return found
    for key, entries in services.items():
        if not isinstance(key, str) or not key.startswith("services/") or not isinstance(entries, list):
            continue
        name = key.removeprefix("services/")
        ports: list[int] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            for value in entry.get("Ports") or []:
                if isinstance(value, str) and ":" in value:
                    try:
                        ports.append(int(value.rsplit(":", 1)[1]))
                    except ValueError:
                        continue
        if ports:
            found[name] = sorted(set(ports))
    return found


def advertise(tsbin: str, sock: str | None, svc: str, port: int, local: int,
              target: str | None = None) -> bool:
    url = target or f"http://127.0.0.1:{local}"
    rc, out, err = ts(tsbin, sock, "serve", f"--service={svc}", "--bg",
                      f"--http={port}", url)
    if rc != 0:
        print(f"[FAIL] 广告失败 {svc}: {(err or out).strip()[:200]}", file=sys.stderr)
        return False
    return True




def _notify(severity: str, msg: str, check: str = "vip-config") -> None:
    """发告警。失败不影响主流程 —— 守护本身比通知重要。

    为什么补这一步（2026-12-12 实测缺口）：serve/VIP 条目丢失过三次，
    每次都**没有任何告警** —— 我是从复核包 FAIL 才发现的。
    补上告警后，丢失会进 /v1/alerts 的 firing 桶。
    """
    try:
        import sys as _sys
        _sys.path.insert(0, str(Path(__file__).resolve().parent))
        import notify  # noqa: PLC0415
        notify.send("unit-mac-03", check, severity, msg)
    except Exception as exc:
        print(f"[warn] 告警发送失败（不影响修复）: {exc}", file=sys.stderr)

def _notify_healed(msg: str, check: str = "vip-config-healed") -> None:
    """发自愈 info 通知并立刻 resolve 同键（同 serve_guard：healed 通知不能永久 firing）。"""
    _notify("info", msg, check=check)
    try:
        import sys as _sys
        _sys.path.insert(0, str(Path(__file__).resolve().parent))
        import notify  # noqa: PLC0415
        notify.resolve("unit-mac-03", check)
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] 自愈通知 resolve 失败（不影响修复）: {exc}", file=sys.stderr)


def main() -> int:
    ap = argparse.ArgumentParser(description="VIP 自愈")
    ap.add_argument("--check", action="store_true", help="只检查不修复")
    args = ap.parse_args()

    tsbin, reason = resolve_ts()
    if not tsbin:
        print(f"[skip] {reason}", file=sys.stderr)
        return 0
    sock = resolve_socket()

    my_ip = local_tailnet_ip(tsbin, sock)
    if not my_ip:
        print("[skip] 无法确定本机 tailnet IPv4，跳过 VIP 守护", file=sys.stderr)
        return 0
    want = expected_vips(my_ip)
    if not want:
        print("[skip] 注册表里没有本机地址声明的 vip 字段")
        return 0

    have = actual_vips(tsbin, sock)
    for svc, ports in network_vips(tsbin, sock).items():
        # CapMap 使用无前缀名称，注册表和 serve Services 使用 svc:<name>。
        service_key = svc if svc.startswith("svc:") else f"svc:{svc}"
        have[service_key] = sorted(set(have.get(service_key, []) + ports))
    missing, wrong = [], []
    for svc, port in want.items():
        ports = have.get(svc)
        if not ports:
            missing.append(svc)
        elif port not in ports:
            wrong.append((svc, ports, port))

    if not missing and not wrong:
        print(f"[ok] VIP 配置完整: {', '.join(f'{k}:{v}' for k, v in sorted(want.items()))}")
        try:
            import sys as _sys
            _sys.path.insert(0, str(Path(__file__).resolve().parent))
            import notify  # noqa: PLC0415
            notify.resolve("unit-mac-03", "vip-config-gap")
        except Exception:
            pass
        return 0

    for svc in missing:
        print(f"[warn] VIP 缺失: {svc}:{want[svc]}（静默丢失 —— 控制面定义可能仍在）")
    if missing or wrong:
        _notify("warn", f"VIP 配置缺失/漂移: 缺 {len(missing)} 个、不符 {len(wrong)} 个"
                        f"（缺失={missing}）", check="vip-config-gap")
    for svc, ports, port in wrong:
        print(f"[warn] VIP 端口不符: {svc} 实际={ports} 期望={port}")

    if args.check:
        print(f"[FAIL] --check 模式：{len(missing) + len(wrong)} 个 VIP 有问题")
        return 1

    # 修复：需要 local_port 才能广告，从注册表找
    if tomllib is None:
        print("[FAIL] 无 tomllib，无法读取 local_port", file=sys.stderr)
        return 2
    cfg = tomllib.loads(REGISTRY.read_text(encoding="utf-8"))
    by_name = {s.get("vip"): s for s in cfg.get("service", []) if s.get("vip")}

    fixed = 0
    for svc in missing:
        s = by_name.get(svc) or {}
        local = s.get("local_port")
        if not local:
            print(f"[FAIL] {svc} 在注册表里没有 local_port，无法自动修复", file=sys.stderr)
            continue
        target = s.get("serve_target") or f"http://127.0.0.1:{local}"
        if advertise(tsbin, sock, svc, want[svc], int(local), target):
            fixed += 1
            print(f"[fixed] {svc} -> {target}")

    if fixed:
        print(f"[done] 修复 {fixed} 个 VIP")
        # 复验
        have2 = actual_vips(tsbin, sock)
        still = [s for s in want if s not in have2]
        if still:
            print(f"[FAIL] 重新广告后仍缺: {still}", file=sys.stderr)
            return 1
        print("[ok] 复验通过")
        _notify_healed(f"VIP 配置已自动恢复（修复 {fixed} 个）", check="vip-config-healed")
        try:
            import sys as _sys
            _sys.path.insert(0, str(Path(__file__).resolve().parent))
            import notify  # noqa: PLC0415
            notify.resolve("unit-mac-03", "vip-config-gap")
        except Exception:
            pass
    return 0 if fixed or (not missing and not wrong) else 1


if __name__ == "__main__":
    raise SystemExit(main())
