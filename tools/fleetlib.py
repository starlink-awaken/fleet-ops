"""fleet-ops 共享库:路径、清单加载与校验。仅标准库,需要 Python >= 3.11(tomllib)。"""
from __future__ import annotations

import os
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
INVENTORY = REPO / "inventory" / "hosts.toml"
CONFIG = REPO / "config"
GENERATED = REPO / "generated"

TIERS = ("T0", "T1", "T2")
ZONES = ("home", "lab", "cloud", "mobile")
REACHES = ("tailnet", "lan", "via", "alias")
STATUSES = ("active", "proposed", "optional", "unregistered")
OSES = ("macos", "linux", "windows", "unknown")


def state_dir() -> Path:
    """运行时状态目录(不入仓)。可用 FLEET_OPS_STATE 覆盖,测试用。"""
    return Path(os.environ.get("FLEET_OPS_STATE", Path.home() / ".local/state/fleet-ops"))


def local_config_dir() -> Path:
    """本机私有配置目录(通道命令、webhook 等,不入仓)。"""
    return Path(os.environ.get("FLEET_OPS_CONFIG", Path.home() / ".config/fleet-ops"))


def local_host_id() -> str | None:
    """本机在清单里的 id:环境变量 FLEET_OPS_HOST,否则读 ~/.config/fleet-ops/host。"""
    env = os.environ.get("FLEET_OPS_HOST")
    if env:
        return env.strip()
    try:
        return (local_config_dir() / "host").read_text().strip() or None
    except OSError:
        return None


def load_toml(path: Path) -> dict:
    with open(path, "rb") as fh:
        return tomllib.load(fh)


def load_inventory(path: Path = INVENTORY) -> list[dict]:
    return load_toml(path)["host"]


def lan_aliases(h: dict) -> list[str]:
    """同网段直连入口的别名列表。

    lan_alias 可以写成单个字符串(旧写法)或字符串列表(一台机器同网段有多个入口时用)。
    统一在这里归一化, 下游不必再判断类型。
    """
    raw = h.get("lan_alias")
    if not raw:
        return []
    if isinstance(raw, str):
        return [raw]
    return [str(x) for x in raw]


def validate(hosts: list[dict]) -> list[str]:
    """返回错误列表;空列表表示通过。"""
    errors: list[str] = []
    ids: dict[str, str] = {}
    names: dict[str, str] = {}  # id/别名/ssh_alias -> 所属 id,防止同名指向两台机器

    def claim(name: str, owner: str, what: str) -> None:
        prev = names.get(name)
        if prev is not None and prev != owner:
            errors.append(f"名称冲突: {what} '{name}' 同时属于 {prev} 和 {owner}")
        names[name] = owner

    for h in hosts:
        hid = h.get("id")
        if not hid:
            errors.append(f"缺少 id: {h}")
            continue
        if hid in ids:
            errors.append(f"重复 id: {hid}")
        ids[hid] = hid
        for key, allowed in (("tier", TIERS), ("zone", ZONES), ("reach", REACHES),
                             ("status", STATUSES), ("os", OSES)):
            if h.get(key) not in allowed:
                errors.append(f"{hid}: {key}={h.get(key)!r} 不在 {allowed}")
        claim(hid, hid, "id")
        for a in h.get("aliases", []):
            claim(a, hid, "别名")
        if h.get("ssh_alias"):
            claim(h["ssh_alias"], hid, "ssh_alias")
        own_names = {hid, *h.get("aliases", []), h.get("ssh_alias")}
        for a in lan_aliases(h):
            claim(a, hid, "lan_alias")
            if a in own_names:
                # 同一个名字出现两次 ⇒ 生成器会出两个 Host 块, ssh 取先匹配的那个,
                # 行为取决于清单顺序 ⇒ 别让它悄悄成立。
                errors.append(f"{hid}: lan_alias '{a}' 与本机其它别名重复")
            if not a.strip():
                errors.append(f"{hid}: lan_alias 不能是空串")

    by_id = {h["id"]: h for h in hosts if "id" in h}
    for h in hosts:
        hid = h.get("id", "?")
        reach = h.get("reach")
        if reach == "tailnet" and not (h.get("tailnet_ip") or h.get("tailnet_name")):
            errors.append(f"{hid}: reach=tailnet 但没有 tailnet_ip/tailnet_name")
        if reach == "lan" and not h.get("lan_ip"):
            errors.append(f"{hid}: reach=lan 但没有 lan_ip")
        if reach == "alias" and not h.get("ssh_alias"):
            errors.append(f"{hid}: reach=alias 但没有 ssh_alias")
        if lan_aliases(h) and not h.get("lan_ip"):
            errors.append(f"{hid}: 有 lan_alias 但没有 lan_ip")
        if reach == "via":
            via = h.get("via")
            if via not in by_id:
                errors.append(f"{hid}: via={via!r} 不存在于清单")
            elif via == hid:
                errors.append(f"{hid}: via 指向自己")
            elif by_id[via].get("reach") == "via":
                errors.append(f"{hid}: 跳板 {via} 自己也是 via,不允许多级跳转")
            if not h.get("lan_ip"):
                errors.append(f"{hid}: reach=via 需要 lan_ip")
        # 防止 IPv6 地址混入(运营商前缀会轮换); wol_mac 是 MAC(冒号分隔)豁免
        for key, val in h.items():
            if isinstance(val, str) and val.count(":") >= 3 and key not in ("notes", "note", "wol_mac"):
                errors.append(f"{hid}: 字段 {key} 看起来像 IPv6 地址,清单里不要写")

    gws = [h["id"] for h in hosts if h.get("role") == "lab-gw" and h.get("status") in ("active", "proposed")]
    if len(gws) > 1:
        errors.append(f"实验网只允许一个 lab-gw,当前有: {gws}")
    return errors


def active(hosts: list[dict]) -> list[dict]:
    return [h for h in hosts if h.get("status") in ("active", "optional")]
