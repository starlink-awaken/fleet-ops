"""fleet-ops 共享库:路径、清单加载与校验。仅标准库,需要 Python >= 3.11(tomllib)。"""
from __future__ import annotations

import ipaddress
import os
import re
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # 节点系统 Python 3.9 无 tomllib，回退 tomli
    try:
        import tomli as tomllib  # type: ignore
    except ModuleNotFoundError:
        tomllib = None  # type: ignore

REPO = Path(__file__).resolve().parent.parent
INVENTORY = REPO / "inventory" / "hosts.toml"
CONFIG = REPO / "config"
GENERATED = REPO / "generated"

TIERS = ("T0", "T1", "T2")
ZONES = ("home", "lab", "cloud", "mobile")
REACHES = ("tailnet", "lan", "via", "alias")
STATUSES = ("active", "proposed", "optional", "unregistered", "retired")
OSES = ("macos", "linux", "windows", "unknown")
CANONICAL_ROLES = (
    "hub", "workstation", "nas", "compute", "inference", "hypervisor",
    "worker", "backup", "infra-ops", "infra-net", "lab-gw", "bot", "vps",
)
NODE_TYPE_LABELS = {
    "compute": "算力",
    "storage": "存储",
    "memory": "记忆",
    "bot": "Bot",
    "app": "应用",
    "ops": "管理",
    "network": "网络",
}
ACCESS_NAME = re.compile(r"(?:home|unit|mobile|cloud)-(?:mac|pc|phone|node|hv|ops|net|bot|vm|nas|vps|router|switch|ap|cpe|mifi)-(?:0[1-9]|[1-9][0-9])")

# 移动终端豁免:iPhone 等个人设备在 tailnet 里,但按命名计划(§57)【不入服务器 inventory】
# ⇒ 台账/漂移检查不得把它们报成"未登记"或"离线遗留"(⚠ 那是假阳性噪音)。
MOBILE_ENDPOINT_NAME = re.compile(r"^mobile-phone-(?:0[1-9]|[1-9][0-9])$")

# 端点台账(机器 × 端点 × 端口)——与 hosts.toml 同文件, 由它投影到各处
ENDPOINT_TRANSPORTS = ("http", "https", "tcp", "ssh", "udp", "tcp+udp")
# UDP 通配监听须显式声明地址族(0.0.0.0 / ::)—— "*" 不够具体
UDP_WILDCARD_BINDS = ("0.0.0.0", "::")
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


def load_volumes(path: Path = INVENTORY) -> list[dict]:
    """⚠ 外置卷角色台账(同文件的顶层 [[volume]] 数组);空则返回 []。

    ⚠⚠⚥ **⚠ 身份是 uuid,卷名(mount)只是它现在长什么样** —— ⚠ 2026-11-10 实测:
    ⚠ `/Volumes/Model` 在 mini 是 1.0 TB USB SSD、在 MBP 是 2 TB PCIe ⇒ 【同名不同物同时存在】;
    ⚠ 而 `/Volumes/Lex` 于 2026-11-10 14:47 原地改名为 `/Volumes/Data` ⇒ ⇒ **改卷名 = 改路径 = 断软链**
    ⇒ ⇒ 各机脚本必须【按 role 解析】,不许写死卷名(⚠ 派生口: tools/volume_resolve.py)。
    """
    return load_toml(path).get("volume", [])


def endpoint_reach(ep: dict, host: dict) -> str:
    """端点的可达面: 推导, 不手写 —— 避免「地址改了、reach 没改」的漂移。

    local   = 只绑 127.0.0.1(仅本机可达)
    tailnet = 绑在 tailnet 地址(跨网可达)
    lan     = 绑在同网段地址(仅同网段可达)—— lan_ip 与 lan_ips 里的地址都算
    any     = 监听声明地址族的全部接口，不代表防火墙放行
    other   = 绑在未登记的地址上(不该出现;validate 会拦)
    """
    bind = (ep.get("bind") or "").strip()
    if bind in ("127.0.0.1", "localhost", "::1"):
        return "local"
    if bind == "*" or (ep.get("transport") == "udp" and bind in UDP_WILDCARD_BINDS):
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


def valid_node_types(value: object) -> bool:
    """接受由已知节点类型组成的无重复列表。"""
    return (isinstance(value, list)
            and all(isinstance(key, str) and key in NODE_TYPE_LABELS for key in value)
            and len(value) == len(set(value)))


def validate(hosts: list[dict]) -> list[str]:
    """返回错误列表;空列表表示通过。"""
    errors: list[str] = []
    ids: dict[str, str] = {}
    names: dict[str, str] = {}  # id/别名/ssh_alias -> 所属 id,防止同名指向两台机器

    def claim(name: str, owner: str, what: str) -> None:
        if not isinstance(name, str) or not name.strip() or any(c.isspace() for c in name):
            errors.append(f"{owner}: {what} 必须是非空且不含空白的名称")
            return
        normalized = name.casefold()
        prev = names.get(normalized)
        if prev is not None and prev != owner:
            errors.append(f"名称冲突: {what} '{name}' 同时属于 {prev} 和 {owner}")
        names[normalized] = owner

    for h in hosts:
        hid = h.get("id")
        if not hid:
            errors.append(f"缺少 id: {h}")
            continue
        if hid in ids:
            errors.append(f"重复 id: {hid}")
        ids[hid] = hid
        access = h.get("access_name")
        if not isinstance(access, str) or not ACCESS_NAME.fullmatch(access):
            errors.append(f"{hid}: access_name={access!r} 必须为小写 <site>-<kind>-NN（01..99）")
        elif access.split("-", 1)[0] != {"lab": "unit"}.get(h.get("zone"), h.get("zone")):
            errors.append(f"{hid}: access_name 的站点与 zone 不一致")
        if isinstance(access, str):
            claim(access, hid, "access_name")
        label = h.get("display_name")
        if (not isinstance(label, str) or not label.strip()
                or any(ord(c) < 32 or ord(c) == 127 or c == "|" for c in label)):
            errors.append(f"{hid}: display_name 必须是非空、不含控制字符或菜单分隔符的显示名")
        if not valid_node_types(h.get("node_types", [])):
            errors.append(f"{hid}: node_types 必须是无重复的列表，可用标签为 {', '.join(NODE_TYPE_LABELS)}")
        for key, allowed in (("tier", TIERS), ("zone", ZONES), ("reach", REACHES),
                             ("status", STATUSES), ("os", OSES)):
            if h.get(key) not in allowed:
                errors.append(f"{hid}: {key}={h.get(key)!r} 不在 {allowed}")
        claim(hid, hid, "id")
        for a in h.get("aliases", []):
            claim(a, hid, "别名")
        if h.get("ssh_alias"):
            claim(h["ssh_alias"], hid, "ssh_alias")
        if h.get("tailnet_name"):
            claim(h["tailnet_name"], hid, "tailnet_name")
        own_names = {str(n).casefold() for n in (hid, *h.get("aliases", []), h.get("ssh_alias"), access) if n}
        for a in lan_aliases(h):
            claim(a, hid, "lan_alias")
            if a.casefold() in own_names:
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


def validate_volumes(hosts: list[dict], volumes: list[dict]) -> list[str]:
    """⚠ 卷角色台账的校验。返回错误列表;空列表表示通过。

    ⚠⚠⚥ **重点拦住「同名不同物」与「同 UUID 记成两个角色」**:
    ⚠ ① 同一台机上【两个角色指向同一个 mount】⇒ ⇒ 那不是两个角色,是一个卷两个角色(须显式登记)
    ⚠ ② 同一个 uuid 出现在两台机上 ⇒ ⇒ 那不是两台机的盘,是同一块盘(须显式登记 former_host)
    ⚠ ③ 外置卷 mount 必须在 /Volumes/ 下，protocol=internal 允许系统内置卷路径
    ⚠ ④ role + host 必须唯一(⚠ 同一台机一个角色只能有一个挂载点)
    """
    errors: list[str] = []
    by_id = {h["id"]: h for h in hosts if "id" in h}
    seen_ids: set[str] = set()
    seen_uuid: dict[str, str] = {}
    seen_role_host: set[tuple[str, str]] = set()
    seen_mount: dict[tuple[str, str], str] = {}

    for vol in volumes:
        vid = vol.get("id")
        if not vid:
            errors.append(f"卷缺少 id: {vol}")
            continue
        if vid in seen_ids:
            errors.append(f"卷 id 重复: {vid}")
        seen_ids.add(vid)

        hid = vol.get("host")
        if hid not in by_id:
            errors.append(f"{vid}: host={hid!r} 不在机器清单里")

        role = vol.get("role")
        if not role:
            errors.append(f"{vid}: 缺少 role")
        elif (hid, role) in seen_role_host:
            errors.append(f"{vid}: 同一台机的角色 {role!r} 登记了两次")
        else:
            seen_role_host.add((hid, role))

        mount = vol.get("mount", "")
        protocol = str(vol.get("protocol") or "").lower()
        valid_mount = mount.startswith("/Volumes/")
        if protocol == "internal":
            valid_mount = mount.startswith("/System/Volumes/") or mount == "/"
        if not valid_mount:
            errors.append(f"{vid}: mount={mount!r} 与 protocol={protocol or 'UNKNOWN'} 不匹配")
        elif (hid, mount) in seen_mount:
            errors.append(f"{vid}: 同一台机两个角色指向同一个 mount {mount!r}"
                          f"(⚠ 那是一个卷两个角色,须显式登记而不是拆成两条)")
        else:
            seen_mount[(hid, mount)] = vid

        uuid = (vol.get("uuid") or "").strip().upper()
        if not uuid:
            errors.append(f"{vid}: 缺少 uuid(⚠ 身份就是 uuid)")
        elif uuid in seen_uuid:
            errors.append(f"{vid}: uuid {uuid} 已在 {seen_uuid[uuid]} 登记"
                          f"(⚠ 同一块盘登记两次 ⇒ 须显式登记 former_host)")
        else:
            seen_uuid[uuid] = vid

    return errors


def _dns_name(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    name = value.removesuffix(".")
    if len(name) <= 253 and all(
        re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
        for label in name.split(".")
    ):
        return name.lower()
    return None


def _valid_health_path(path: object) -> bool:
    return (isinstance(path, str) and re.fullmatch(r"/(?:[A-Za-z0-9._~-]+/)*[A-Za-z0-9._~-]+", path) is not None
            and not {".", ".."}.intersection(path.split("/")))


def _validate_endpoint_health(ep: dict, host: dict, by_id: dict) -> list[str]:
    prefix = f"{ep['id']}: health"
    health = ep["health"]
    if not isinstance(health, dict):
        return [f"{prefix} 必须是表"]

    kind = health.get("type")
    if kind == "dns":
        fields = {"type", "name", "zone", "expected_a", "soa_serial"}
    elif kind == "https-summary":
        fields = {"type", "name", "path", "source", "ca_sha256", "expiry_warn_days", "gateway"}
    else:
        return [f"{prefix}.type 必须为 dns 或 https-summary"]

    errors = [f"{prefix}.{key} 不是 {kind} 健康检查字段" for key in sorted(health.keys() - fields)]
    name = _dns_name(health.get("name"))
    if name is None:
        errors.append(f"{prefix}.name 必须是 DNS 名称")

    if kind == "dns":
        if ep.get("transport") != "tcp+udp" or endpoint_reach(ep, host) != "tailnet":
            errors.append(f"{prefix}.type=dns 要求 tcp+udp 并绑定该机 Tailnet 地址")
        zone = _dns_name(health.get("zone"))
        if zone is None:
            errors.append(f"{prefix}.zone 必须是 DNS 区域名")
        elif name and name != zone and not name.endswith(f".{zone}"):
            errors.append(f"{prefix}.name 必须位于 health.zone 内")
        expected_a = health.get("expected_a")
        try:
            if not isinstance(expected_a, str):
                raise ValueError
            ipaddress.IPv4Address(expected_a)
        except ValueError:
            errors.append(f"{prefix}.expected_a 必须是 IPv4 地址")
        serial = health.get("soa_serial")
        if type(serial) is not int or not 0 <= serial < 2**32:
            errors.append(f"{prefix}.soa_serial 必须是 32 位无符号整数")
    else:
        if ep.get("transport") != "https":
            errors.append(f"{prefix}.type=https-summary 要求 https")
        path = health.get("path")
        if not _valid_health_path(path):
            errors.append(f"{prefix}.path 必须是有效的绝对 URL 路径")
        source = health.get("source")
        if not isinstance(source, str) or source not in by_id:
            errors.append(f"{prefix}.source 必须是清单里的采集主机 id")
        fingerprint = health.get("ca_sha256")
        if not isinstance(fingerprint, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", fingerprint):
            errors.append(f"{prefix}.ca_sha256 必须是 64 位十六进制 SHA-256 指纹")
        if "expiry_warn_days" in health:
            days = health["expiry_warn_days"]
            if type(days) is not int or not 1 <= days <= 180:
                errors.append(f"{prefix}.expiry_warn_days 必须是 1–180 的整数")
        if "gateway" in health:
            gateway = health["gateway"]
            gateway_prefix = f"{prefix}.gateway"
            if not isinstance(gateway, dict) or gateway.keys() != {"liveness_path", "readiness_path", "node"}:
                errors.append(f"{gateway_prefix} 必须包含 liveness_path、readiness_path 和 node")
            else:
                paths = (gateway["liveness_path"], gateway["readiness_path"])
                if not all(_valid_health_path(value) for value in paths):
                    errors.append(f"{gateway_prefix} 需要两个有效的绝对 URL 路径")
                elif paths[0] == paths[1] or path in paths:
                    errors.append(f"{gateway_prefix} 的两个路径和摘要路径必须互不相同")
                node = gateway["node"]
                if (not isinstance(node, str)
                        or not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", node)):
                    errors.append(f"{gateway_prefix}.node 必须是单个 DNS 标签")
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

        transport = ep.get("transport")
        if transport not in ENDPOINT_TRANSPORTS:
            errors.append(f"{eid}: transport={transport!r} 不在 {ENDPOINT_TRANSPORTS}")
        if ep.get("api", "none") not in ENDPOINT_APIS:
            errors.append(f"{eid}: api={ep.get('api')!r} 不在 {ENDPOINT_APIS}")
        if ep.get("status", "active") not in ENDPOINT_STATUSES:
            errors.append(f"{eid}: status={ep.get('status')!r} 不在 {ENDPOINT_STATUSES}")
        if ep.get("kind") and ep["kind"] not in ENDPOINT_KINDS:
            errors.append(f"{eid}: kind={ep.get('kind')!r} 不在 {ENDPOINT_KINDS}")

        bind = (ep.get("bind") or "").strip()
        allowed = {"127.0.0.1", "localhost", "*"}
        if transport == "udp":
            if ep.get("api", "none") != "none" or ep.get("kind"):
                errors.append(f"{eid}: UDP 端点须使用 api=none，且 kind 必须为空")
            allowed.update(UDP_WILDCARD_BINDS)
            if bind == "*":
                errors.append(f"{eid}: UDP 通配监听须显式声明地址族，使用 0.0.0.0 或 ::")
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
        if "health" in ep:
            errors.extend(_validate_endpoint_health(ep, host, by_id))
    return errors


def active(hosts: list[dict]) -> list[dict]:
    return [h for h in hosts if h.get("status") in ("active", "optional")]


# ───────────────── swap 残留判据(判定侧与检测侧共用这一份) ─────────────────
# 2026-12-11(台账 §0.87)。判据组是 [swap_residue](config/thresholds.toml)。
#
# 为什么规则只能有一份实现: 判定侧(告警面 collect.py)与检测侧(漂移面 drift_check.py)
# 必须**永远同口径** ⇒ ⇒ 同一条规则只能有一份代码 ⇒ ⇒ 放这里两边都 import。
SWAP_RESIDUE_GROUP = "swap_residue"
# 崩溃现场(2026-12-05 unit-mac-04 内核 panic)的两个百分比 —— panic 日志原文:
#   "Compressor Info: 21% of compressed pages limit (OK) and 100% of segments limit (BAD)
#    with 100 swapfiles and LOW swap space"
# ⇒ ⇒ 「崩溃现场」是可以被**现场读数复现**的, 不必靠猜。
SWAP_SIG_KEYS = ("compressor_seg_pct", "compressor_pages_pct")


def _num(value: object) -> float | None:
    """数值化: bool 不算数(它是 int 的子类, 会让 True 变成 1.0)。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def swap_residue_assessment(metrics: dict, thr: dict) -> dict:
    """判定「swap 高位」是当前内存压力, 还是低紧迫度的历史换出残留。

    返回 {"verdict": str, "residue": bool, "detail": dict}。
    verdict:
      "unknown"   —— 判据读不到或阈值组不完整 ⇒ ⇒ **不判残留**(读不到 ≠ 没有)
      "pressure"  —— 当前 RAM 有压力(mem_used_pct ≥ pressure_pct)
      "tight"     —— swap 空间真挤(swap_free_mb < min_headroom_mb)
      "panic_sig" —— compressor 到了 2026-12-05 崩溃现场的那个比值 ⇒ ⇒ 一律当真风险
      "residue"   —— 全部通过 ⇒ ⇒ 历史换出残留(紧迫度低)

    ⚠ panic_sig 护栏的适用性: 只有 macOS 有 compressor(⇒ panic_sig 标记)。
      平台**不适用**(Linux)⇒ 跳过该护栏; 平台适用但**读不到**⇒ ⇒ 不可判定 ⇒ ⇒ 不判残留
      (「读不到 ≠ 没有」)。这条区分靠探针的 panic_sig 标记承担, 不能靠"键缺了就当不适用"。
    """
    cfg = thr.get(SWAP_RESIDUE_GROUP)
    cfg = cfg if isinstance(cfg, dict) else {}
    pressure_pct = _num(cfg.get("pressure_pct"))
    min_headroom = _num(cfg.get("min_headroom_mb"))
    relief_pct = _num(cfg.get("relief_pct"))
    relief_headroom = _num(cfg.get("relief_min_headroom_mb"))
    seg_alarm = _num(cfg.get("segments_alarm_pct"))
    comp_alarm = _num(cfg.get("compressed_alarm_pct"))
    detail: dict = {
        "pressure_pct": pressure_pct,
        "min_headroom_mb": min_headroom,
        "segments_alarm_pct": seg_alarm,
        "compressed_alarm_pct": comp_alarm,
    }
    # 阈值组不完整 ⇒ ⇒ 无法判定(不许用默认值蒙过去)。
    if None in (pressure_pct, min_headroom, seg_alarm, comp_alarm):
        detail["missing_thresholds"] = sorted(
            k for k, v in (("pressure_pct", pressure_pct), ("min_headroom_mb", min_headroom),
                           ("segments_alarm_pct", seg_alarm), ("compressed_alarm_pct", comp_alarm))
            if v is None)
        return {"verdict": "unknown", "residue": False, "detail": detail}

    mem = _num(metrics.get("mem_used_pct"))
    free = _num(metrics.get("swap_free_mb"))
    detail["mem_used_pct"] = mem
    detail["swap_free_mb"] = free
    if mem is None or free is None:
        detail["missing_metrics"] = [k for k, v in (("mem_used_pct", mem), ("swap_free_mb", free))
                                     if v is None]
        return {"verdict": "unknown", "residue": False, "detail": detail}
    if mem >= pressure_pct:
        return {"verdict": "pressure", "residue": False, "detail": detail}

    # panic 现场护栏(仅在平台适用时)。⚠ 顺序: 它比③更硬 —— 「就是崩溃现场那个状态」
    #   是最强的真风险理由 ⇒⇒ 命中它就以此定性(文案也要点明为什么)。
    sig_missing = False
    if metrics.get("panic_sig"):
        seg = _num(metrics.get("compressor_seg_pct"))
        comp = _num(metrics.get("compressor_pages_pct"))
        detail["compressor_seg_pct"] = seg
        detail["compressor_pages_pct"] = comp
        if seg is None or comp is None:
            sig_missing = True          # 平台适用但读不到 ⇒⇒ 记下来, 后面再决定怎么定性
        elif seg >= seg_alarm or comp >= comp_alarm:
            return {"verdict": "panic_sig", "residue": False, "detail": detail}
    relief_ok = (
        relief_pct is not None and relief_headroom is not None
        and mem < relief_pct and free >= relief_headroom
    )
    if relief_ok:
        detail["relief_applied"] = True
    if free < min_headroom and not relief_ok:
        # swap 空间真挤 —— 这条比"百分比读不到"更硬 ⇒⇒ 即便百分比缺失也按它定性。
        # 例外: 满足 main 2026-12-13 低内存压力放宽(relief_pct/relief_min_headroom_mb)时继续走残留判定。
        return {"verdict": "tight", "residue": False, "detail": detail}
    if sig_missing:
        detail["missing_metrics"] = [k for k, v in (("compressor_seg_pct", detail.get("compressor_seg_pct")),
                                                    ("compressor_pages_pct", detail.get("compressor_pages_pct")))
                                     if v is None]
        return {"verdict": "unknown", "residue": False, "detail": detail}
    return {"verdict": "residue", "residue": True, "detail": detail}
