#!/opt/homebrew/bin/python3.13
# /// script
# requires-python = ">=3.11"
# ///
"""derpMap 期望值 vs 本机生效值的一致性核对。

  derp_map_check.py [--check] [--notify] [--json] [--config config/derp_map.toml] [--tailscale PATH]

读 config/derp_map.toml 的期望值, 与 `tailscale debug derp-map` 的生效值逐字段比对:
region 是否存在 / HostName / IPv4 / CertName。

退出码: 0 = 一致, 1 = 有漂移(控制台与期望值不一致),
2 = 读不到期望值文件 / 期望值文件非法 / 期望集为空 / 读不到生效值(全是仓内或环境问题,
绝不报成"控制台漂移", 否则运维会被引到错误的方向去排查)。

⚠ `--check` 是**兼容别名**: 本工具默认行为就是检查(不带 flag 即可)⇒ ⇒ 早期版本把
  `--check` 当成非法参数拒掉(exit 2), 那属"命令写错"而非"检查没通过"⇒ ⇒ 现在接受它,
  但**语义完全不变**(0 一致 / 1 漂移 / 2 仓内或环境问题)。

⚠ `--notify` 把结果送进 fleet-ops 告警通道, 且**两个键分开**:
  · `derp-map-ssot` —— 控制台漂移(去改控制台)
  · `derp-map-tool` —— 工具/期望值侧的问题(**不是控制台漂移**, 别顺着控制台查)
  退出码 2 只会点亮后者 ⇒ ⇒ 告警本身不会把人引到错的方向。

为什么要有它: 改控制台的 derpMap 以前要同批同步四处仓内文件, 漏一处就是静默漂移;
现在期望值只有一份(config/derp_map.toml), 漂移由本工具当场抓出来。

那几处(本工具只负责"期望值 ↔ 生效值", 不替它们改):
  - ⚠ 2026-12-09 起**少了一处**: tools/derp_tls_check.py 的在册端点表**由本文件派生**
    (load_endpoints()), 不再是手抄的第二份 ⇒ ⇒ 两处期望值再也不可能各说各话
  - probes.d/derp_tcp.sh(拨的是 DNS 名 derp-bj2.fshwjw.top 与 derp.fshwjw.top)
  - inventory/hosts.toml 的 tencent-sh / bd-bj notes
  - config/expiry.toml 的 derp-le-certs 条目
⇒ 控制台改完derpMap, 这几处 + 本文件要同批同步, 再跑本工具收口。
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import notify
from fleetlib import local_host_id

DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "config" / "derp_map.toml"

# 期望值文件的字段类型契约: region_id 必须是整数, 其余字段必须是字符串。
# 类型非法 ⇒ ExpectedConfigError(退出码 2)—— 绝不报成"控制台漂移"(退出码 1):
# 那种字段会在 compare() 里被当成一次**假漂移**, 把运维引到控制台去改没坏的东西。
STR_FIELDS = ("code", "name", "hostname", "ipv4", "cert_name", "note")
# Tailscale 公共 Region 使用低编号，自建 Region 使用 900+。只审计自建编号段，
# 避免把公共 DERP 的正常存在误报成控制面漂移。
CUSTOM_REGION_MIN = 900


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
    expected_ids = {row["region_id"] for row in expected or ()}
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
    # 只把自建编号段里的额外 Region 视为漂移。公共 DERP 由 Tailscale 控制，
    # 不属于本仓 derpMap 期望值，也不应被本工具要求逐一登记。
    effective_regions = (effective or {}).get("Regions") or {}
    for raw_rid in effective_regions:
        try:
            rid = int(raw_rid)
        except (TypeError, ValueError):
            continue
        if rid >= CUSTOM_REGION_MIN and rid not in expected_ids:
            drift.append({"region_id": rid, "field": "unexpected_region",
                          "expected": "(不在仓内期望值)", "actual": "(控制面存在)"})
    return drift


def effective_map(binary: str | None = None, timeout: int = 15) -> dict:
    """读本机生效 derp-map。binary=None ⇒ 调用时解析 tailscale CLI 路径。"""
    binary = binary or resolve_tailscale()
    proc = subprocess.run([binary, "debug", "derp-map"], capture_output=True, text=True,
                          timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"tailscale debug derp-map 失败: {proc.stderr.strip()[:200]}")
    return json.loads(proc.stdout)


def _alert(host: str, rc: int, detail: str) -> None:
    """把核对结果送进告警通道。**两个键分开**: 控制台漂移与工具侧问题必须能分辨。

    退出码 2(读不到期望值 / 期望值非法 / 读不到生效值)⇒ ⇒ 只点亮 `derp-map-tool`
    ⇒ ⇒ 告警文案明说"不是控制台漂移"⇒ ⇒ 不会把人引到控制台去改没坏的东西。
    ⚠⚠ 退出码 2 时 `derp-map-ssot` **原样保留**(既不点亮也不清除): 读不到生效值 ⇒
      **没有证据**说控制台已经一致 ⇒ ⇒ 顺手清掉它就是把一条真实的漂移静默吞掉
      ⇒ ⇒ 这就是本仓那条「读不到 ≠ 没有」的口径。
    """
    if rc == 0:
        notify.resolve(host, "derp-map-ssot")
        notify.resolve(host, "derp-map-tool")
    elif rc == 1:
        notify.send(host, "derp-map-ssot", "warn", f"derpMap 与期望值不一致: {detail}")
        notify.resolve(host, "derp-map-tool")
    else:
        notify.send(host, "derp-map-tool", "crit",
                    f"derpMap 核对工具侧问题(不是控制台漂移, 别去改控制台): {detail}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="derpMap 期望值 vs 生效值核对")
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    ap.add_argument("--tailscale", default=None,
                    help="tailscale CLI 路径(默认调用时按 PATH / ~/.local/bin 解析)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--check", action="store_true",
                    help="兼容别名: 本工具默认行为就是检查, 带不带它语义完全一样")
    ap.add_argument("--notify", action="store_true",
                    help="把结果送进 fleet-ops 告警通道(控制台漂移与工具侧问题分两个键)")
    args = ap.parse_args(argv)

    # 期望值侧的问题(读不到 / TOML 非法 / 字段非法 / 期望集为空)都是仓内配置问题,
    # 退出码 2 —— 绝不能报成"控制台漂移"(那是 1), 否则排查方向会被带偏。
    host = local_host_id() or "derp-map-check"
    try:
        expected = load_expected(args.config)
    except ExpectedConfigError as exc:
        print(str(exc), file=sys.stderr)
        if args.notify:
            _alert(host, 2, str(exc))
        return 2
    if not expected:
        print(f"期望值文件里没有 [[region]] 条目(什么都没检查却报一致 = 假绿灯): {args.config}",
              file=sys.stderr)
        if args.notify:
            _alert(host, 2, "期望值文件里没有 [[region]] 条目")
        return 2

    try:
        effective = effective_map(args.tailscale)
    except (OSError, subprocess.SubprocessError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"读取生效 derp-map 失败: {exc}", file=sys.stderr)
        if args.notify:
            _alert(host, 2, f"读取生效 derp-map 失败: {exc}")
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
    if args.notify:
        if drift:
            detail = "; ".join(
                f"region {d['region_id']} 字段 {d['field']}: 期望 {d['expected']!r} / 实际 {d['actual']!r}"
                for d in drift
            )
            _alert(host, 1, detail)
        else:
            _alert(host, 0, "")
    return 1 if drift else 0


if __name__ == "__main__":
    raise SystemExit(main())
