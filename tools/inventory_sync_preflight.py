#!/usr/bin/env python3
"""清单同步前的 preflight 门禁:「清单先行、代码未到」的**可判定**版本。

事故(2026-12-10, 台账 §0.36): 清单同步把 7 台云区 VPS 的 `reach` 由 alias 改成
tailnet ⇒ ⇒ 采集器的固定观察者路径**直接拒收**它们(observation_result=profile_invalid)
⇒ ⇒ 7 台同时 noaccess, up 从 29 掉到 22 ⇒ ⇒ 而域级键喊的是「网段断电/出口故障」
⇒ ⇒ 喊错方向 ⇒ ⇒ 现场是靠人盯 up 计数才发现的。

为什么这个工具是**独立**的(而不是塞进 inventory_gen 或 collect):
  · 它必须能检查**目标机上那个版本的**采集器 ⇒ ⇒ 不能 import 目标机的代码
    (目标机可能是另一个版本, 甚至不可信)⇒ ⇒ 契约只能在这里**独立编码**。
  · 独立编码 ⇒ ⇒ 会漂 ⇒ ⇒ 防漂靠 **tests/test_inventory_sync_preflight.py 里的
    一致性守卫**: 那条用例直接拿仓库里的 collect.py 当靶子, 逐字段比对本工具编码的
    契约与 collect.py 的真实判据 ⇒ ⇒ 两者不一致 ⇒ ⇒ **CI 直接红** ⇒ ⇒ 必须同步更新。
  · 它**不改任何东西**: 只读候选清单 + 目标采集器 ⇒ ⇒ 只给判定。

判据分两级(门禁只拦「同步过去就一定坏」的项, 不拦「已经坏着」的项):
  · **阻断**(退出码 1): 同步过去 ⇒ ⇒ 采集器**必然采不到** ⇒ ⇒ 必须先改清单。
  · **提示**(退出码仍是 0): 已经坏着、但同步不会让它更坏 ⇒ ⇒ 只报, 不拦。
  · **不可判**(退出码 2): 判据读不到(目标采集器里没有观察者表等)⇒ ⇒ 交人工判断,
    既不放行也不当作拒绝。

用法:
  tools/inventory_sync_preflight.py                      # 查本仓清单 vs 本仓采集器
  tools/inventory_sync_preflight.py --inventory <清单> --collector <目标机的 tools/collect.py>
  tools/inventory_sync_preflight.py --json

⚠ `--collector` 必须指向**目标机上那一份** collect.py(不是本仓最新的)⇒ ⇒ 因为要判的是
  「这份清单配**目标机现有**的采集器行不行」⇒ ⇒ 目标机版本落后 ⇒ ⇒ 才判得出不合约。
  典型用法: 同步脚本先把目标机的 collect.py 拉到临时目录, 再跑本工具, 退出码非 0 ⇒ ⇒ 拒绝同步。
"""
from __future__ import annotations

import argparse
import ast
import json
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

# 清单里 reach 的合法取值(与 inventory/hosts.toml 头部注释同源)。
REACH_VALUES = ("alias", "lan", "via", "tailnet")

# VPS 固定观察者路径对清单的要求(独立编码, 与 tools/collect.py 的
# load_vps_observer() 保持一致 ⇒ ⇒ 一致性由测试守卫, 见本文件末尾与测试文件)。
VPS_CONTRACT = {"zone": "cloud", "role": "vps", "os": "linux", "reach": "alias"}
VPS_CONTRACT_STATUSES = ("active", "optional")
# 例外: 这台的观察者走 lan, 且 lan_ip 必须是观察表里登记的那个地址。
VPS_LAN_EXCEPTIONS = {"tencent-light-01"}


class Undecidable(Exception):
    """判据读不到 ⇒ ⇒ 不可判 ⇒ ⇒ 交人工, 不自动放行。"""


def load_hosts(path: Path) -> list[dict]:
    """读候选清单。返回主机条目列表(保留原始字段)。"""
    with path.open("rb") as fh:
        data = tomllib.load(fh)
    raw = data.get("host", [])
    if isinstance(raw, dict):
        return [{"id": k, **v} for k, v in raw.items() if isinstance(v, dict)]
    return [h for h in raw if isinstance(h, dict)]


def observer_targets(collector: Path) -> dict[str, tuple]:
    """从**目标采集器**里抽出 VPS 固定观察者表 {host_id: (address, port, fingerprint)}。

    用 ast 而不是 import: 目标机上的采集器可能是另一个版本, 或有 import 副作用 ⇒ ⇒
    只做**静态**读取 ⇒ ⇒ 不执行它的任何代码。
    抽不到 ⇒ ⇒ 抛 Undecidable(不可判)⇒ ⇒ 绝不当作「没有观察者路径」。
    """
    try:
        tree = ast.parse(collector.read_text(encoding="utf-8"))
    except (OSError, SyntaxError) as exc:
        raise Undecidable(f"目标采集器读不到或语法错: {exc}") from exc
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id == "VPS_OBSERVER_TARGETS":
                try:
                    table = ast.literal_eval(node.value)
                except (ValueError, SyntaxError) as exc:
                    raise Undecidable(f"观察者表不是字面量, 无法静态读取: {exc}") from exc
                if not isinstance(table, dict):
                    raise Undecidable("观察者表不是字典")
                return table
    raise Undecidable("目标采集器里没有 VPS_OBSERVER_TARGETS —— "
                      "要么它没有固定观察者路径, 要么它已改名 ⇒ ⇒ 不可判")


def _mismatches(host: dict, targets: dict) -> list[str]:
    """这台主机的清单字段与观察者契约差在哪(逐字段点名)。"""
    expected = dict(VPS_CONTRACT)
    expected["ssh_alias"] = host.get("id")
    if host.get("id") in VPS_LAN_EXCEPTIONS:
        expected["reach"] = "lan"
        expected["lan_ip"] = (targets.get(host["id"]) or ("",))[0]
    bad = []
    if host.get("status") not in VPS_CONTRACT_STATUSES:
        bad.append(f"status(期望 {'/'.join(VPS_CONTRACT_STATUSES)}, 实得 {host.get('status')!r})")
    for key, value in expected.items():
        if host.get(key) != value:
            bad.append(f"{key}(期望 {value!r}, 实得 {host.get(key)!r})")
    return bad


def preflight(hosts: list[dict], targets: dict) -> tuple[list[dict], list[dict]]:
    """返回 (阻断项, 提示项)。两个列表的元素都是 {kind, key, msg}。"""
    blocking: list[dict] = []
    advisory: list[dict] = []
    by_id = {h.get("id"): h for h in hosts}

    for host in hosts:
        hid = host.get("id")
        if not hid:
            blocking.append({"kind": "no-id", "key": "<无 id>", "msg": "清单里有条目没有 id"})
            continue
        reach = host.get("reach")
        if reach not in REACH_VALUES:
            # 采集器与生成器都不认识这个口径(生成器会把非 alias/tailnet 一律当 lan)
            blocking.append({"kind": "reach-enum", "key": hid,
                             "msg": f"{hid} 的 reach={reach!r} 不在合法取值 {REACH_VALUES} 内 ⇒ ⇒ "
                                    f"采集器与生成器都不认这个口径"})

    # ① 阻断: 会走观察者路径的主机, 清单必须满足观察者契约(否则采集器直接拒收)
    for hid in sorted(targets):
        host = by_id.get(hid)
        if host is None:
            advisory.append({"kind": "observer-dead-entry", "key": hid,
                             "msg": f"目标采集器的观察者表里有 {hid}, 但候选清单里没有 ⇒ ⇒ "
                                    f"它不会被采集(若是有意保留的冷备, 可忽略)"})
            continue
        bad = _mismatches(host, targets)
        if bad:
            blocking.append({"kind": "vps-contract", "key": hid,
                             "msg": f"{hid} 会被采集器走固定观察者路径, 但清单不合约: "
                                    f"{'、'.join(bad)} ⇒ ⇒ 采集器会**直接拒收**它 ⇒ ⇒ 必然采不到"})

    # ② 提示: 清单声明了云区 VPS 角色, 但不在观察者表里 ⇒ ⇒ 不会被观察者路径采集
    #   (实测 bwg2 就是这个形状: 走通用 alias 通道, 已连续失败 1335 次)
    for host in hosts:
        hid = host.get("id")
        if hid in targets:
            continue
        if host.get("zone") == "cloud" and host.get("role") == "vps":
            advisory.append({"kind": "vps-not-in-table", "key": hid,
                             "msg": f"{hid} 声明 zone=cloud/role=vps, 但不在目标采集器的观察者表里 "
                                    f"⇒ ⇒ 它不会走固定观察者路径, 只能走通用 alias 通道"})
    return blocking, advisory


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--inventory", type=Path, default=REPO / "inventory" / "hosts.toml",
                    help="候选清单路径(默认本仓清单)")
    ap.add_argument("--collector", type=Path, default=REPO / "tools" / "collect.py",
                    help="目标采集器路径(默认本仓采集器)")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    a = ap.parse_args()

    try:
        hosts = load_hosts(a.inventory)
        targets = observer_targets(a.collector)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        print(f"[不可判] 清单读不到: {exc}", file=sys.stderr)
        return 2
    except Undecidable as exc:
        print(f"[不可判] {exc}", file=sys.stderr)
        return 2

    blocking, advisory = preflight(hosts, targets)
    if a.json:
        print(json.dumps({"blocking": blocking, "advisory": advisory}, ensure_ascii=False, indent=2))
    else:
        for item in blocking:
            print(f"[阻断] {item['kind']}: {item['msg']}")
        for item in advisory:
            print(f"[提示] {item['kind']}: {item['msg']}")
        if not blocking:
            print(f"preflight 放行: 无阻断项(提示 {len(advisory)} 条)")
    return 1 if blocking else 0


if __name__ == "__main__":
    sys.exit(main())
