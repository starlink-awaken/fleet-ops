#!/usr/bin/env python3
"""服务运维规范校验器 —— 把 harness/SERVICE-OPS.md 里可机器判定的部分强制起来。

规范若只写在文档里，下一次新增服务照样会偏离。本工具的目的：
**让"不符合规范的注册表"在 CI / make norm 阶段就红，而不是等到线上出问题。**

校验项（全部来自 SERVICE-OPS.md §2/§3/§6）：
  1. registry 可解析，schema 已知
  2. 每条 service 必需字段齐全：name / host / address / local_port / expose / tier / health_path / owner
  3. expose ∈ {gateway, serve, native, none} —— 只有这四种，无第五种
  4. expected ∈ {running, stopped}（缺省视为 running）
  5. health_path 以 / 开头（否则无法判活）
  6. host 必须在 inventory/hosts.toml 存在，且不是 retired/unregistered
  7. name 不得重复
  8. manage 若声明则格式合法（kind:target）

用法：
    python3 tools/norm_check.py            # 校验，违规即退出码 1
    python3 tools/norm_check.py --strict   # 警告也当失败（CI 用）
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # py<3.11
    try:
        import tomli as tomllib  # type: ignore
    except ModuleNotFoundError:
        print("[FAIL] 需要 Python 3.11+ 的 tomllib（或 pip install tomli）", file=sys.stderr)
        raise SystemExit(2)

REPO = Path(__file__).resolve().parent.parent
REGISTRY = REPO / "config" / "tailscale-service-registry.toml"
HOSTS = REPO / "inventory" / "hosts.toml"

ALLOWED_EXPOSE = {"gateway", "serve", "native", "none"}
ALLOWED_EXPECTED = {"running", "stopped"}
ALLOWED_TIERS = {"T0", "T1", "T2"}
ALLOWED_PROTOCOL = {"http", "https", "tcp", "udp"}
# 字段名以 registry 实况为准（local_port 而非 port，address 为 tailnet IPv4）
REQUIRED = ("name", "host", "address", "local_port", "expose", "protocol", "health_path", "tier", "owner")


def load(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"[FAIL] 无法解析 {path}: {exc}", file=sys.stderr)
        raise SystemExit(2)


def check(registry_path: Path = REGISTRY, hosts_path: Path = HOSTS) -> tuple[list[str], list[str]]:
    """返回 (errors, warns)。抽成函数便于测试——**校验器必须能被负向测试**，
    否则"永远通过"的绿灯等于没有校验。"""
    errors: list[str] = []
    warns: list[str] = []

    reg = load(registry_path)
    hostscfg = load(hosts_path)
    # ⚠ 必须同时按 id 与 access_name 索引（2026-12-17 实测）：
    #   registry 里 `host = "unit-ops-02"` 是 access_name，而 id 是 `genesis-obs-01`
    #   ⇒ 只按 id 索引会产生 39 处假违规（"host 不在 inventory"）。
    #   同一台机器两个名字都该被认。
    hosts = {}
    for _h in hostscfg.get("host", []):
        for _k in (_h.get("id"), _h.get("access_name"), _h.get("tailnet_name")):
            if _k:
                hosts[_k] = _h
    services = reg.get("service", [])

    if not isinstance(services, list) or not services:
        errors.append("registry 里没有任何 [[service]]，规范要求至少登记已曝光面")
        services = []

    seen: dict[str, int] = {}
    for i, s in enumerate(services, 1):
        tag = s.get("name") or f"#{i}"

        for f in REQUIRED:
            if s.get(f) in (None, ""):
                errors.append(f"[{tag}] 缺必需字段 `{f}`")

        if s.get("expose") and s["expose"] not in ALLOWED_EXPOSE:
            errors.append(f"[{tag}] expose=`{s['expose']}` 非法，只允许 {sorted(ALLOWED_EXPOSE)}")
        exp = s.get("expected", "running")
        if exp not in ALLOWED_EXPECTED:
            errors.append(f"[{tag}] expected=`{exp}` 非法，只允许 {sorted(ALLOWED_EXPECTED)}")
        if s.get("tier") and s["tier"] not in ALLOWED_TIERS:
            errors.append(f"[{tag}] tier=`{s['tier']}` 非法，只允许 {sorted(ALLOWED_TIERS)}")

        hp = s.get("health_path")
        if hp and not str(hp).startswith("/"):
            errors.append(f"[{tag}] health_path=`{hp}` 必须以 / 开头（否则无法判活）")

        port = s.get("local_port")
        if port is not None and not (isinstance(port, int) and 1 <= port <= 65535):
            errors.append(f"[{tag}] local_port=`{port}` 非法（1..65535）")
        addr = s.get("address")
        if addr:
            octets = str(addr).split(".")
            if len(octets) != 4 or not all(o.isdigit() and 0 <= int(o) <= 255 for o in octets):
                errors.append(f"[{tag}] address=`{addr}` 不是合法 IPv4")
            elif not str(addr).startswith("100."):
                warns.append(f"[{tag}] address=`{addr}` 不在 100.64.0.0/10 tailnet 网段，"
                             f"跨 tailnet 访问需另确认")
        proto = s.get("protocol")
        if proto and proto not in ALLOWED_PROTOCOL:
            errors.append(f"[{tag}] protocol=`{proto}` 非法，只允许 {sorted(ALLOWED_PROTOCOL)}")

        host = s.get("host")
        if host:
            h = hosts.get(host)
            if h is None:
                errors.append(f"[{tag}] host=`{host}` 不在 inventory/hosts.toml")
            elif h.get("status") in ("retired", "unregistered"):
                errors.append(
                    f"[{tag}] host=`{host}` 状态={h['status']}，退役/未登记主机不得登记服务")

        if s.get("name"):
            seen[s["name"]] = seen.get(s["name"], 0) + 1

        m = s.get("manage")
        if m:
            parts = str(m).split(":", 1)
            if len(parts) != 2 or not parts[0] or not parts[1]:
                errors.append(f"[{tag}] manage=`{m}` 需形如 kind:target")

    for name, n in seen.items():
        if n > 1:
            errors.append(f"name=`{name}` 重复 {n} 次（registry 要求唯一）")

    for s in services:
        if s.get("expose") == "serve" and not s.get("health_path"):
            warns.append(f"[{s.get('name')}] expose=serve 但无 health_path，serve 是否注册无法验证")

    return errors, warns


def main() -> int:
    ap = argparse.ArgumentParser(description="服务运维规范校验")
    ap.add_argument("--strict", action="store_true", help="警告也视为失败")
    ap.add_argument("--registry", default=str(REGISTRY))
    ap.add_argument("--hosts", default=str(HOSTS))
    args = ap.parse_args()

    errors, warns = check(Path(args.registry), Path(args.hosts))
    services = len(load(Path(args.registry)).get("service", []))
    hosts = len(load(Path(args.hosts)).get("host", []))

    print(f"=== SERVICE-OPS 规范校验（{services} 条服务 / {hosts} 台主机）===")
    for w in warns:
        print(f"  WARN  {w}")
    for e in errors:
        print(f"  ERROR {e}")

    if errors:
        print(f"\n[FAIL] {len(errors)} 处违规 —— 见 harness/SERVICE-OPS.md")
        return 1
    if warns and args.strict:
        print(f"\n[FAIL] --strict：{len(warns)} 处警告视为失败")
        return 1
    print(f"\n[OK] 规范通过{f'（{len(warns)} 处警告）' if warns else ''}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
