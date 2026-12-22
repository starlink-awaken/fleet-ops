#!/opt/homebrew/bin/python3.13
# /// script
# requires-python = ">=3.11"
# ///
"""DERP region 与代理白名单的一致性检查。

背景 (2026-12-21, 台账 §0.88):
    新增 DERP Region 906 (tencent-light / 82.156.154.76) 时, 只更新了
    config/derp_map.toml, 没有同步 tools/ts_controlplane_proxy.py 的
    DEFAULT_ALLOW_FLEET_DERP_HOSTS ⇒ ⇒ 我们**自己的代理**把自家 DERP 服务器
    判成 403 ⇒ ⇒ 全部节点 Health 挂着 "could not connect to Tencent-Light",
    日志 20 分钟重试 233 次, 而 derper 本身完全正常(probe 200/0.2s)。

    这类问题极难查: 服务正常、网络正常、节点在线, 只有代理那层在静默拒绝
    ⇒ ⇒ 必须变成机器检查, 不能再靠人记「加 region 要顺手改白名单」。

判据(两条, 都是**集合包含**关系, 不做拨测):
    1. 每个在册 region 的拨号主机(hostname, 或指纹钉住时的 ipv4)必须出现在
       DEFAULT_ALLOW_FLEET_DERP_HOSTS 里;
    2. 白名单里每个 IP/自建域名都必须有对应的在册 region
       (防「白名单留着已撤收端点」——那是多放行一个死目标)。

退出码: 0 = 一致; 1 = 不一致(附具体缺失/多余项); 2 = 配置或白名单读不出来。
"""
from __future__ import annotations

import argparse
import re
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import ts_controlplane_proxy as proxy  # noqa: E402

DERP_MAP_CONFIG = ROOT / "config" / "derp_map.toml"
PROXY_SOURCE = ROOT / "tools" / "ts_controlplane_proxy.py"

# 白名单里允许存在、但不对应任何在册 region 的条目。
# 每条都必须写明理由(注释里已说明), 否则视为「白名单留着死目标」。
KNOWN_RETIRED: dict[str, str] = {
    "derp-bj2.fshwjw.top": "倒备(bd-bj 的 derp-bj2, 已退位但仍保留 IP pin)",
    "120.48.23.127": "倒备裸 IP(同上)",
    "43.173.115.36": "候选备用(tencent-sv, 9443 + IP sha256-raw 证书, 尚未纳管为 region)",
}


def load_region_dial_hosts() -> dict[str, str]:
    """config/derp_map.toml → {拨号主机: region 描述}。

    拨号主机取法与控制面/数据面一致:
      · sha256-raw 指纹钉住 ⇒ 节点 IPv4 == hostname, 按 **IP** 拨
      · 未钉住 ⇒ 按 **hostname** 拨
    """
    from derp_tls_check import EndpointConfigError, load_endpoints

    try:
        endpoints = load_endpoints(DERP_MAP_CONFIG)
    except EndpointConfigError as exc:
        raise SystemExit(f"无法读取在册端点表: {exc}") from exc

    hosts: dict[str, str] = {}
    for ep in endpoints:
        host = str(ep["hostname"])
        if "cert_sha256" in ep:
            # 指纹钉住时 IPv4 必等于 hostname(load_endpoints 已校验), 拨号用 IP 形态
            host = str(ep["hostname"])
        rid = ep["region_id"]
        label = ep["label"]
        hosts[host] = f"region {rid} ({label})"
    return hosts


def load_allowlist() -> frozenset[str]:
    """从代理模块读白名单(而不是重新正则抠源码)⇒ 只认真正生效的那份。"""
    return frozenset(proxy.DEFAULT_ALLOW_FLEET_DERP_HOSTS)


def resolve_ip(host: str) -> str | None:
    """域名 → 当前解析到的 IPv4。解析失败返回 None。

    为什么需要: region 900/901 的 hostname 是 derp.fshwjw.top(按域名拨), 但白名单里
    同时登记了它解析出的裸 IP(43.142.115.242), 用来兜住「控制台按 IP 解析」的形态。
    ⇒ 这类 IP 不能判成「不在册的死目标」, 要解析回域名再认。
    """
    try:
        return socket.gethostbyname(host)
    except (OSError, UnicodeError):
        return None


def check() -> tuple[list[str], list[str]]:
    projection = projection_check()
    return projection["missing_from_allowlist"], projection["stale_in_allowlist"]


def projection_check() -> dict[str, object]:
    """返回 DERP 映射到代理白名单的完整机器判定投影。

    ``KNOWN_RETIRED`` 是有理由的显式例外，单独列在 ``exceptions``，不会被
    当成当前 region 的放行项，也不会被静默丢弃。
    """
    dial_hosts = load_region_dial_hosts()
    allowed = load_allowlist()

    missing = [f"{host} —— {desc}" for host, desc in sorted(dial_hosts.items()) if host not in allowed]

    # 把「域名 → 解析到的 IPv4」也视为在册(白名单为兜住控制台按 IP 解析的形态而登记)
    resolved = {ip for ip in (resolve_ip(h) for h in dial_hosts) if ip}

    extra = []
    for host in sorted(allowed):
        if host in dial_hosts or host in KNOWN_RETIRED or host in resolved:
            continue
        # 只对「自建形态」(带 fshwjw.top 或裸 IPv4)提示; 公共域名不在此表管
        if "fshwjw.top" in host or re.fullmatch(r"\d+\.\d+\.\d+\.\d+", host):
            extra.append(host)
    exceptions = [
        {"host": host, "reason": KNOWN_RETIRED[host]}
        for host in sorted(allowed & KNOWN_RETIRED.keys())
    ]
    expected = sorted(dial_hosts)
    active_allowed = sorted(host for host in allowed if host not in KNOWN_RETIRED)
    return {
        "missing_from_allowlist": missing,
        "stale_in_allowlist": extra,
        "projection": {
            "expected_dial_hosts": expected,
            "active_allowlist_hosts": active_allowed,
            "status": "MATCH" if not missing and not extra else "DRIFT",
        },
        "exceptions": exceptions,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="校验 DERP region 与代理白名单一致")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)

    result = projection_check()
    missing = result["missing_from_allowlist"]
    extra = result["stale_in_allowlist"]
    if args.json:
        import json

        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        if missing:
            print("❌ 在册 DERP region 未登记进代理白名单(会被自家代理 403):")
            for item in missing:
                print(f"   - {item}")
            print(f"   修法: tools/ts_controlplane_proxy.py 的 DEFAULT_ALLOW_FLEET_DERP_HOSTS")
        if extra:
            print("⚠ 代理白名单里有不在册的自建端点(可能已撤收):")
            for item in extra:
                print(f"   - {item}")
        if not missing and not extra:
            print(f"✅ 一致: {len(load_region_dial_hosts())} 个在册 region 全在代理白名单内")
    return 0 if not missing and not extra else 1


if __name__ == "__main__":
    raise SystemExit(main())
