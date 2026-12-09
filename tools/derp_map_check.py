#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""derpMap 期望值 vs 本机生效值的一致性核对。

  derp_map_check.py [--json] [--config config/derp_map.toml] [--tailscale PATH]

读 config/derp_map.toml 的期望值, 与 `tailscale debug derp-map` 的生效值逐字段比对:
region 是否存在 / HostName / IPv4 / CertName。

退出码: 0 = 一致, 1 = 有漂移(控制台与期望值不一致),
2 = 读不到期望值文件 / 期望值文件非法 / 期望集为空 / 读不到生效值(全是仓内或环境问题,
绝不报成"控制台漂移", 否则运维会被引到错误的方向去排查)。

为什么要有它: 改控制台的 derpMap 以前要同批同步四处仓内文件, 漏一处就是静默漂移;
现在期望值只有一份(config/derp_map.toml), 漂移由本工具当场抓出来。

那四处(本工具只负责"期望值 ↔ 生效值", 不替它们改):
  - tools/derp_tls_check.py 的 DERP_ENDPOINTS(2026-12-09 起两条都在册 derp.fshwjw.top,
    900 与 901 同机; 无 cert_sha256 ⇒ 走"没钉住"那一支)
  - probes.d/derp_tcp.sh(拨的是 DNS 名 derp-bj2.fshwjw.top 与 derp.fshwjw.top)
  - inventory/hosts.toml 的 tencent-sh / bd-bj notes
  - config/expiry.toml 的 derp-le-certs 条目
⇒ 控制台改完derpMap, 这四处 + 本文件要同批同步, 再跑本工具收口。

⚠ 本工具**不带 --check**: 默认行为就是检查(退出码 0 = 一致 / 1 = 有漂移 / 2 = 仓内或环境问题)。
  带 --check 会被 argparse 当成非法参数拒掉(exit 2), 那属"命令写错", 不是"检查没通过"。
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "config" / "derp_map.toml"

# 期望值文件的字段类型契约: region_id 必须是整数, 其余字段必须是字符串。
# 类型非法 ⇒ ExpectedConfigError(退出码 2)—— 绝不报成"控制台漂移"(退出码 1):
# 那种字段会在 compare() 里被当成一次**假漂移**, 把运维引到控制台去改没坏的东西。
STR_FIELDS = ("code", "name", "hostname", "ipv4", "cert_name", "note")


class ExpectedConfigError(Exception):
    """期望值文件读不到 / 非法 —— 仓内配置问题, 不是控制台漂移(主流程退出码 2)。"""


def resolve_tailscale() -> str:
    """调用时解析 tailscale CLI 路径(不在导入期定死)。

    CLI 可能事后才装、PATH 也可能变 ⇒ 导入期求值会留下过时的默认值。
    两种情形都覆盖: PATH 上的 tailscale; 本机 wrapper ~/.local/bin/tailscale。
    """
    return shutil.which("tailscale") or str(Path.home() / ".local/bin/tailscale")


def load_expected(path) -> list[dict]:
    """config/derp_map.toml → [{region_id, code, name, hostname, ipv4, cert_name, note}]。

    读不到 / 不是 UTF-8 / TOML 非法 / 字段类型非法 ⇒ 抛 ExpectedConfigError, 由主流程
    按"读不到期望值"退出 2 —— 绝不把仓内文件的毛病报成"控制台漂移"(那是 1)。
    """
    p = Path(path)
    try:
        # 显式 UTF-8: 期望值文件里有中文注释, 编码必须确定 —— 否则非 UTF-8 的文件
        # 会以 UnicodeDecodeError 穿透 main(), Python 以退出码 1 结束, 正好撞上
        # "控制台漂移"的语义(2026-12-05 最终评审 I-3)。
        text = p.read_text(encoding="utf-8")
    except OSError as exc:
        raise ExpectedConfigError(f"期望值文件读不到: {p} ({exc})") from exc
    except UnicodeDecodeError as exc:
        raise ExpectedConfigError(f"期望值文件不是合法的 UTF-8 文本: {p} ({exc})") from exc
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ExpectedConfigError(f"期望值文件 TOML 非法: {p} ({exc})") from exc
    out = []
    for row in data.get("region") or ():
        try:
            rid = row["region_id"]
        except (AttributeError, KeyError, TypeError) as exc:
            raise ExpectedConfigError(f"期望值文件字段非法: {p} ({exc})") from exc
        if isinstance(rid, bool) or not isinstance(rid, int):
            raise ExpectedConfigError(
                f"期望值文件字段非法: {p} (region_id 必须是整数, 实际 {type(rid).__name__})")
        item = {"region_id": rid}
        for field in STR_FIELDS:
            value = row.get(field, "")
            if not isinstance(value, str):
                raise ExpectedConfigError(
                    f"期望值文件字段非法: {p} "
                    f"(字段 {field} 必须是字符串, 实际 {type(value).__name__})")
            item[field] = value
        out.append(item)
    return out


def _nodes(effective: dict, region_id: int) -> list[dict]:
    regions = (effective or {}).get("Regions") or {}
    region = regions.get(str(region_id)) or {}
    return region.get("Nodes") or []


def compare(expected: list[dict], effective: dict) -> list[dict]:
    """期望值 vs 生效值 → 漂移列表[{region_id, field, expected, actual}]。"""
    drift: list[dict] = []
    for row in expected or ():
        rid = row["region_id"]
        nodes = _nodes(effective, rid)
        if not nodes:
            drift.append({"region_id": rid, "field": "region",
                          "expected": row.get("hostname", ""), "actual": "(缺失)"})
            continue
        node = nodes[0]
        for field, key in (("hostname", "HostName"), ("ipv4", "IPv4"), ("cert_name", "CertName")):
            want = row.get(field, "") or ""
            got = node.get(key, "") or ""
            if want != got:
                drift.append({"region_id": rid, "field": field, "expected": want, "actual": got})
    return drift


def effective_map(binary: str | None = None, timeout: int = 15) -> dict:
    """读本机生效 derp-map。binary=None ⇒ 调用时解析 tailscale CLI 路径。"""
    binary = binary or resolve_tailscale()
    proc = subprocess.run([binary, "debug", "derp-map"], capture_output=True, text=True,
                          timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"tailscale debug derp-map 失败: {proc.stderr.strip()[:200]}")
    return json.loads(proc.stdout)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="derpMap 期望值 vs 生效值核对")
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    ap.add_argument("--tailscale", default=None,
                    help="tailscale CLI 路径(默认调用时按 PATH / ~/.local/bin 解析)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    # 期望值侧的问题(读不到 / TOML 非法 / 字段非法 / 期望集为空)都是仓内配置问题,
    # 退出码 2 —— 绝不能报成"控制台漂移"(那是 1), 否则排查方向会被带偏。
    try:
        expected = load_expected(args.config)
    except ExpectedConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if not expected:
        print(f"期望值文件里没有 [[region]] 条目(什么都没检查却报一致 = 假绿灯): {args.config}",
              file=sys.stderr)
        return 2

    try:
        effective = effective_map(args.tailscale)
    except (OSError, subprocess.SubprocessError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"读取生效 derp-map 失败: {exc}", file=sys.stderr)
        return 2

    drift = compare(expected, effective)
    if args.json:
        print(json.dumps({"drift": drift, "ok": not drift}, ensure_ascii=False, indent=2))
    else:
        for row in expected:
            rid = row["region_id"]
            if any(d["region_id"] == rid for d in drift):
                print(f"DRIFT {rid} {row.get('code', '')} {row['hostname']}")
            else:
                print(f"OK    {rid} {row.get('code', '')} {row['hostname']}")
        for item in drift:
            print(f"  · region {item['region_id']} 字段 {item['field']}: "
                  f"期望 {item['expected']!r} / 实际 {item['actual']!r}")
    return 1 if drift else 0


if __name__ == "__main__":
    raise SystemExit(main())
