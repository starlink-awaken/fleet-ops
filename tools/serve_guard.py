#!/usr/bin/env python3
"""运维中枢 - Tailscale Serve 配置自愈检查（V6.3 双机制版）。

## 定位

本脚本是「Tailscale 服务暴露三层模型」中 L2a（serve 机制）的自愈器：

    L3 注册表 config/tailscale-service-registry.toml  ← 唯一策略源
         │ 派生（按本机 tailnet IP 匹配 address）
         ▼
    L2a serve（本脚本负责）      L2b forward（tailnet_forward.py 负责）
         │                              │
         ▼                              ▼
    L1 应用绑定层（127.0.0.1 / tailnet IP）

**只对 expose="serve" 的服务负责**；expose="native" 由转发器负责，本脚本不碰。

## 与旧版的差异（2026-12-10 修正）

1. **socket 自适应**：旧版硬编码 `/var/run/tailscale.brew.sock`，在 MBP（socket 为
   `/var/run/tailscaled.socket`）上直接 FAIL。现按 `TAILSCALE_SOCKET` 环境变量 →
   brew socket → 默认 socket 依次探测，取第一个能连通的。
2. **期望从注册表派生**：旧版硬编码 3000/18633（只适用 unit-mac-03）。现按本机
   tailnet IPv4 匹配注册表 `address`，只取 `expose == "serve"` 的项。
3. **失败语义区分**：socket 不存在 / daemon 未运行 / 配置漂移，分别报不同信息与退出码。
4. **无期望即 PASS**：本机没有 serve 服务时直接通过（MBP 正是这种情况）。

## 边界（诚实声明）

本脚本只能保证「serve 配置存在且正确」，**不能保证 tailscaled 让 handler 真正生效**。
serve 在 macOS 上存在 handler 与监听地址不一致的上游竞态（见报告 §6.10）；
这也是部分节点改用 expose="native" 的原因。因此本脚本评 **L3**，不是 L4。

## 退出码

    0  配置完整，或本机无 serve 期望
    1  配置缺失/漂移（--check 模式），或重建后仍缺失
    2  环境不可用（tailscale CLI 缺失 / 无可用 socket / daemon 未运行）
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # Python 3.9/3.10 回退（与 tools/slo_monitor.py 一致）
    try:
        import tomli as tomllib  # type: ignore
    except ModuleNotFoundError:
        tomllib = None  # type: ignore

TS_BIN = "/opt/homebrew/bin/tailscale"
REPO = Path(__file__).resolve().parent.parent
SERVICE_REGISTRY = REPO / "config" / "tailscale-service-registry.toml"

# socket 探测顺序：显式环境变量优先，其后是两种常见布局，最后是 CLI 默认。
SOCKET_CANDIDATES = [
    os.environ.get("TAILSCALE_SOCKET"),
    "/var/run/tailscale.brew.sock",
    "/var/run/tailscaled.socket",
]

# 环境不可用时的退出码
EXIT_UNUSABLE = 2


def _ts(socket_path: str | None, *args: str) -> tuple[int, str, str]:
    cmd = [TS_BIN]
    if socket_path:
        cmd.append(f"--socket={socket_path}")
    cmd.extend(args)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        return 124, "", "tailscale CLI timeout"
    return proc.returncode, proc.stdout, proc.stderr


def resolve_socket() -> tuple[str | None, str]:
    """返回 (可用 socket, 失败原因)。所有候选都不可用时 socket=None。"""
    if not Path(TS_BIN).exists():
        return None, f"{TS_BIN} 不存在（非 brew tailscaled 节点）"
    tried = []
    for cand in SOCKET_CANDIDATES:
        if cand is None:
            # CLI 默认 socket
            rc, _out, _err = _ts(None, "status", "--json")
            tried.append("(default)")
            if rc == 0:
                return None, ""
            continue
        if not Path(cand).exists():
            tried.append(f"{cand}(不存在)")
            continue
        rc, _out, _err = _ts(cand, "status", "--json")
        tried.append(cand)
        if rc == 0:
            return cand, ""
    return None, "无可用 socket；尝试过: " + ", ".join(tried)


def local_tailnet_ipv4(socket_path: str | None) -> str | None:
    rc, out, _err = _ts(socket_path, "ip", "-4")
    if rc != 0:
        return None
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("100."):
            return line
    return None


def expected_from_registry(my_ip: str | None) -> dict[int, str]:
    """按本机 tailnet IP 从注册表派生期望的 serve 端点。"""
    if tomllib is None:
        return {}
    if not SERVICE_REGISTRY.exists():
        return {}
    try:
        cfg = tomllib.loads(SERVICE_REGISTRY.read_text(encoding="utf-8"))
    except Exception:
        return {}
    expected: dict[int, str] = {}
    for s in cfg.get("service", []):
        if s.get("expose") != "serve":
            continue
        # expected=stopped 表示“登记但不应发布”（接管演练预案等）——
        # serve_guard 若把它当期望会在 --apply 时误发布（2026-12-17 发现）。
        if s.get("expected") == "stopped":
            continue
        if my_ip and s.get("address") and s.get("address") != my_ip:
            continue
        port = s.get("local_port")
        if not port:
            continue
        expected[int(port)] = f"http://127.0.0.1:{port}"
    return expected


def current_targets(socket_path: str | None) -> dict[int, str]:
    rc, out, err = _ts(socket_path, "serve", "status", "--json")
    if rc != 0:
        print(f"[warn] 读取 serve 状态失败: {err.strip()[:160]}", file=sys.stderr)
        return {}
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return {}
    found: dict[int, str] = {}
    for key, handlers in (data.get("Web") or {}).items():
        if ":" not in key:
            continue
        try:
            port = int(key.rsplit(":", 1)[1])
        except ValueError:
            continue
        proxy = (handlers.get("Handlers") or {}).get("/", {}).get("Proxy")
        if proxy:
            found[port] = proxy
    return found


def apply_serve(socket_path: str | None, port: int, target: str) -> bool:
    rc, _out, err = _ts(socket_path, "serve", "--bg", f"--http={port}", target)
    if rc != 0:
        print(f"[FAIL] serve 下发失败 :{port} -> {target}: {err.strip()[:200]}", file=sys.stderr)
        return False
    return True




def _notify_se(severity: str, msg: str, check: str = "serve-config") -> None:
    """发告警。失败不影响主流程。

    2026-12-12 实测：serve 条目丢失过三次，每次都**没有告警** —
    只有跨机访问才暴露（本机自检仍 200）。补上后丢失会进 /v1/alerts。
    """
    try:
        import sys as _sys
        _sys.path.insert(0, str(REPO / "tools"))
        import notify  # noqa: PLC0415
        notify.send("unit-mac-03", check, severity, msg)
    except Exception as exc:
        print(f"[warn] 告警发送失败（不影响修复）: {exc}", file=sys.stderr)

def _notify_se_healed(msg: str, check: str = "serve-config-healed") -> None:
    """发自愈 info 通知并立刻 resolve 同键。

    2026-12-31 实测：healed 通知 send 后从未 resolve ⇒ 条目永久 firing，
    24h 后落进 services_api 的 stale 桶并带「上报源可能已断」的误导提示。
    """
    _notify_se("info", msg, check=check)
    try:
        import sys as _sys
        _sys.path.insert(0, str(REPO / "tools"))
        import notify  # noqa: PLC0415
        notify.resolve("unit-mac-03", check)
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] 自愈通知 resolve 失败（不影响修复）: {exc}", file=sys.stderr)


def detect_drift(actual: dict[int, str], expected: dict[int, str]) -> list[int]:
    return [p for p, target in expected.items() if actual.get(p) != target]


def main() -> int:
    ap = argparse.ArgumentParser(description="Tailscale Serve 配置自愈（V6.3 双机制版）")
    ap.add_argument("--check", action="store_true", help="只检查不自愈")
    ap.add_argument("--verbose", action="store_true", help="打印派生的期望与 socket")
    args = ap.parse_args()

    socket_path, reason = resolve_socket()
    if socket_path is None and reason:
        if "不存在（非 brew" in reason:
            print(f"[skip] {reason}", file=sys.stderr)
            return 0
        print(f"[UNUSABLE] {reason}", file=sys.stderr)
        return EXIT_UNUSABLE

    # 没有 TOML 解析器就不能派生期望——静默放行会造成假 PASS，必须明确报错。
    if tomllib is None:
        print(
            "[UNUSABLE] 当前 Python 无 tomllib/tomli，无法读取服务注册表。\n"
            "           请用 /opt/homebrew/bin/python3.13 运行本脚本。",
            file=sys.stderr,
        )
        return EXIT_UNUSABLE

    my_ip = local_tailnet_ipv4(socket_path)
    expected = expected_from_registry(my_ip)

    if args.verbose:
        print(f"  socket={socket_path or '(default)'} my_ip={my_ip or '(未知)'}")
        print(f"  期望端点={expected}")

    if not expected:
        print(f"[ok] 本机({my_ip or '未知 IP'})无 serve 期望（不是 tailnet 暴露节点）")
        return 0

    actual = current_targets(socket_path)
    gaps = detect_drift(actual, expected)
    if gaps:
        # 用独立 key：与"已修复"分开，避免被 notify 去重合并
        _notify_se("warn", f"Serve 配置缺失/漂移: {gaps}（本机自检可能仍 200，"
                            f"只有跨机访问才暴露）", check="serve-config-gap")

    if not gaps:
        print("[ok] Serve 配置完整: " + ", ".join(f":{p}->{t}" for p, t in sorted(expected.items())))
        # 配置已完整 ⇒ 主动 resolve 历史 gap 告警（否则它会一直 firing）
        try:
            import sys as _sys
            _sys.path.insert(0, str(REPO / "tools"))
            import notify  # noqa: PLC0415
            notify.resolve("unit-mac-03", "serve-config-gap")
        except Exception:
            pass
        return 0

    print(f"[warn] Serve 配置缺失/漂移端口: {gaps}", file=sys.stderr)
    if args.check:
        return 1

    ok = True
    for port in gaps:
        if apply_serve(socket_path, port, expected[port]):
            print(f"[ok] 已重建 serve :{port} -> {expected[port]}")
        else:
            ok = False

    after = current_targets(socket_path)
    still = detect_drift(after, expected)
    if still:
        print(f"[FAIL] 重建后仍缺失: {still}", file=sys.stderr)
        return 1
    print("[ok] Serve 配置已恢复完整")
    _notify_se_healed(f"Serve 配置已自动重建（{len(gaps)} 条）", check="serve-config-healed")
    # 必须同时 resolve gap 告警 —— 否则它会永远 firing（实测踩到）
    try:
        import sys as _sys
        _sys.path.insert(0, str(REPO / "tools"))
        import notify  # noqa: PLC0415
        notify.resolve("unit-mac-03", "serve-config-gap")
    except Exception:
        pass
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
