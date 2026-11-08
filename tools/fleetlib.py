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

# 端点台账(机器 × 端点 × 端口)——与 hosts.toml 同文件, 由它投影到各处
ENDPOINT_TRANSPORTS = ("http", "https", "tcp", "ssh")
ENDPOINT_APIS = ("openai-v1", "lm-studio-native", "omlx-app", "dash", "none")
ENDPOINT_STATUSES = ("active", "planned", "retired")
ENDPOINT_KINDS = ("omlx_app", "lm_studio", "ollama", "lm_link")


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


def load_endpoints(path: Path = INVENTORY) -> list[dict]:
    """端点台账(同文件的顶层 [[endpoint]] 数组);空则返回 []。"""
    return load_toml(path).get("endpoint", [])


def endpoint_reach(ep: dict, host: dict) -> str:
    """端点的可达面: 推导, 不手写 —— 避免「地址改了、reach 没改」的漂移。

    local   = 只绑 127.0.0.1(仅本机可达)
    tailnet = 绑在 tailnet 地址(跨网可达)
    lan     = 绑在同网段地址(仅同网段可达)—— lan_ip 与 lan_ips 里的地址都算
    other   = 绑在未登记的地址上(不该出现;validate 会拦)
    """
    bind = (ep.get("bind") or "").strip()
    if bind in ("127.0.0.1", "localhost", "::1"):
        return "local"
    if bind == "*":
        return "any"
    if host.get("tailnet_ip") and bind == host["tailnet_ip"]:
        return "tailnet"
    if host.get("lan_ip") and bind == host["lan_ip"]:
        return "lan"
    if bind in lan_ips(host):
        return "lan"
    return "other"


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


def lan_ips(h: dict) -> list[str]:
    """该机登记过的全部 LAN 地址(一台机器同网段可能有多块网卡地址)。

    lan_ips 可以写成单个字符串或字符串列表; 统一在这里归一化, 下游不必再判断类型。
    """
    raw = h.get("lan_ips")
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


def validate_endpoints(hosts: list[dict], endpoints: list[dict]) -> list[str]:
    """端点台账的校验。返回错误列表;空列表表示通过。

    重点拦住「端口搬了家」: bind 必须是该机登记过的地址(127.0.0.1 / tailnet_ip / lan_ip / lan_ips),
    否则端点会指向一台没人登记的机器 —— 这正是 2026-11-08 omlxc 噪声的成因。
    """
    errors: list[str] = []
    by_id = {h["id"]: h for h in hosts if "id" in h}
    seen_ids: dict[str, bool] = {}
    seen_sockets: dict[tuple, str] = {}

    for ep in endpoints:
        eid = ep.get("id")
        if not eid:
            errors.append(f"端点缺少 id: {ep}")
            continue
        if eid in seen_ids:
            errors.append(f"端点 id 重复: {eid}")
        seen_ids[eid] = True

        hid = ep.get("host")
        host = by_id.get(hid)
        if host is None:
            errors.append(f"{eid}: host={hid!r} 不在机器清单里")
            continue

        port = ep.get("port")
        if not isinstance(port, int) or not (1 <= port <= 65535):
            errors.append(f"{eid}: port={port!r} 不在 1..65535")
            continue

        if ep.get("transport") not in ENDPOINT_TRANSPORTS:
            errors.append(f"{eid}: transport={ep.get('transport')!r} 不在 {ENDPOINT_TRANSPORTS}")
        if ep.get("api", "none") not in ENDPOINT_APIS:
            errors.append(f"{eid}: api={ep.get('api')!r} 不在 {ENDPOINT_APIS}")
        if ep.get("status", "active") not in ENDPOINT_STATUSES:
            errors.append(f"{eid}: status={ep.get('status')!r} 不在 {ENDPOINT_STATUSES}")
        if ep.get("kind") and ep["kind"] not in ENDPOINT_KINDS:
            errors.append(f"{eid}: kind={ep.get('kind')!r} 不在 {ENDPOINT_KINDS}")

        bind = (ep.get("bind") or "").strip()
        allowed = {"127.0.0.1", "localhost", "*"}
        for key in ("tailnet_ip", "lan_ip"):
            if host.get(key):
                allowed.add(host[key])
        # 一台机器同网段可能有多块网卡地址(如 MBP 的 en0 + en10)⇒ lan_ips 里的地址
        # 与 lan_ip 同等有效; 没写 lan_ips 的机器行为不变。
        allowed.update(lan_ips(host))
        if bind not in allowed:
            errors.append(f"{eid}: bind={bind!r} 不是该机登记过的地址 {sorted(allowed)}")

        sock = (hid, bind, port)
        if sock in seen_sockets:
            errors.append(f"端点冲突: {hid} 的 {bind}:{port} 同时登记在 {seen_sockets[sock]} 与 {eid}")
        seen_sockets[sock] = eid

        if bind.count(":") >= 3:
            errors.append(f"{eid}: bind 看起来像 IPv6 地址, 清单里不要写")
    return errors


def active(hosts: list[dict]) -> list[dict]:
    return [h for h in hosts if h.get("status") in ("active", "optional")]
