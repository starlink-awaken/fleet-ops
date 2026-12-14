"""面板侧直读探针 —— 温度 / 风扇 / 外置卷用量(只读)。

为什么走面板直读, 而不是干等采集器:
  采集中枢的远端探针机制正在演进(远端固定探针 + 专用 observer 账号),
  新增指标要随探针版本一起分发, 不是改一行配置就能生效;
  面板这一侧本来就有"现场直读"的先例(网络设施层), SSH 取温度/风扇/卷用量
  **只读**: 不写 state.json / history.jsonl / alerts.json, 不改机器配置。

采样口径只有一个来源: probes.d/*.sh —— 采集器推送远端、面板直读,
  两边跑的是同一段脚本 ⇒ 数值必然一致, 不会出现"采集器一个温度、面板另一个"。

为什么合并成一次 SSH:
  一台机器一次连接跑完所有片段(片段之间只输出 key=value, 互不干扰),
  比每个片段各开一条 SSH 省一个数量级的握手。

直读片段的选择(白名单, 不是全目录):
  · hw_sensors.sh —— 温度/风扇, 秒级, 无网络副作用;
  · vol_usage.sh —— 外置卷用量, 秒级(每卷 df 最多等 5 秒), 无副作用;
  · 不跑 derp_tcp / dns_poison / intranet_reach / sec_status ——
    它们会产生对外连接(拨测/DNS/内网), 放在面板刷新路径上是副作用, 不合适。

纪律:
  · 只读: 只跑 sensors / powermetrics / df(读), 不发任何写操作;
  · 拿不到就整条没有: 不填 0, 不填"正常";
  · 有界: 目标机器有上限、并发有上限、单台超时、总预算有上限;
  · 缓存: 结果带 TTL, 避免每次刷新都打一轮 SSH。
"""
from __future__ import annotations

import asyncio
import re
import socket
import time
from pathlib import Path

CACHE_TTL_SECONDS = 180
SSH_CONNECT_TIMEOUT = 5
SSH_RUN_TIMEOUT = 20
FALLBACK_RUN_TIMEOUT = 10      # 兜底别名(同网段直连)给的时间
TOTAL_BUDGET_SECONDS = 90.0
MAX_TARGETS = 40
CONCURRENCY = 4

# 直读片段白名单(见模块说明)
DIRECT_FRAGMENTS = ("hw_sensors.sh", "vol_usage.sh")

# 远端探针的调用形状 —— **必须与守卫白名单逐字节一致**。
# ⚠ 2026-12-11 实测坑: 这里原来发的是裸 `sh -s`(少一个 `--`)⇒ 被 unit-mac-04 的
#   collector-guard 按「不是白名单形状」拒绝 —— 该机 ssh-guard.log 累计 **694 次 deny**
#   (节律 202 秒一轮 = 本模块的 180s 缓存 TTL + 开销)⇒ 面板对 unit-mac-04 的直读是**瞎的**,
#   而面板本身不报错(拿不到就整条没有)⇒ 属「静默失效」。
#   ⇒ 守卫只放行采集器那个形状 `sh -s --` ⇒ **改发送方去对齐契约**, 而不是放宽守卫
#     (放宽守卫 = 拿「多一把钥匙」换「面板能看见」⇒ 代价与收益不成比例)。
#   ⚠ `--` 只是「选项到此为止」的分隔符, 后面不接参数 ⇒ 与裸 `sh -s` 的能力**完全等价**。
REMOTE_PROBE_CMD = ("sh", "-s", "--")

REPO_ROOT = Path(__file__).resolve().parent.parent
PROBE_DIR = REPO_ROOT / "probes.d"
if not PROBE_DIR.is_dir():                      # 仓不在预期位置时的兜底
    PROBE_DIR = Path.home() / "Project/fleet-ops/probes.d"
FLEET_SSH_CONFIG = REPO_ROOT / "generated/ssh_config.fleet"

# vol_<BASE>_used_pct(BASE 大写化, 非字母数字换 _)
_VOL_RE = re.compile(r"^vol_([A-Z0-9_]+)_used_pct$")

_cache: dict = {"at": 0.0, "data": None}
_alias_cache: dict = {"at": 0.0, "aliases": None}


def probe_script() -> str:
    """拼直读片段 —— 采样口径的唯一来源。读不到就空(不猜, 不自己另写一份)。"""
    parts: list[str] = []
    for name in DIRECT_FRAGMENTS:
        try:
            body = (PROBE_DIR / name).read_text().strip()
        except OSError:
            continue
        if body:
            parts.append(f"# --- probes.d/{name} ---\n{body}")
    return "\n".join(parts)


def parse_probe(text: str) -> dict:
    """key=value → {temp_c, fan_rpm, therm_pressure, vol_<BASE>_used_pct, vol_mounts}。

    只认这几类键: 硬件三个整数键 + 卷用量数值键 + 卷现场全集(text)。
    认不得的键一律丢弃 —— 直读不能变成"什么键都往面板塞"的通道。
    """
    out: dict = {}
    for line in (text or "").splitlines():
        key, sep, value = line.partition("=")
        if not sep:
            continue
        key = key.strip()
        value = value.strip()
        if key in ("temp_c", "fan_rpm", "therm_pressure"):
            try:
                out[key] = int(float(value))
            except ValueError:
                continue
        elif key == "vol_mounts":
            if value:
                out[key] = value
        elif _VOL_RE.match(key):
            try:
                out[key] = float(value)
            except ValueError:
                continue
    return out


def fleet_aliases() -> set[str] | None:
    """generated/ssh_config.fleet 里的 Host 别名集合(缓存 60s)。

    只有这个集合里的别名才能被直读命中 —— 云端 VPS 的别名只在家机的
    ~/.ssh/config 里, 用 -F fleet 配置会把它们全部变成"解析不了"。
    读不到配置文件 ⇒ 返回 None(不按别名过滤, 交给 ssh 自己解析)。
    """
    now = time.time()
    if _alias_cache["aliases"] is not None and now - _alias_cache["at"] < 60:
        return _alias_cache["aliases"]
    aliases: set[str] = set()
    try:
        for line in FLEET_SSH_CONFIG.read_text().splitlines():
            line = line.strip()
            if not line.startswith("Host "):
                continue
            for token in line[5:].split():
                aliases.add(token)
    except OSError:
        aliases = None
    _alias_cache.update(at=now, aliases=aliases)
    return aliases


def local_aliases() -> set[str]:
    """指向【本机】的 ssh 别名(本机主机名出现在那个 Host 块里)。

    为什么需要: 面板跑在哪台机上, 那台机自连 SSH 要 6~10s(2026-12-04 实测:
    MBP 自连 LAN 6s / 自连 tailnet 10s, 而别的机连 MBP 只要 0.6s ⇒ 是自连的
    回环路径慢, 不是 sshd 慢)。本机直读不必绕这一圈 —— 直接跑片段。
    """
    try:
        names = {socket.gethostname(), socket.getfqdn()}
    except OSError:
        return set()
    names.discard("")
    out: set[str] = set()
    try:
        text = FLEET_SSH_CONFIG.read_text()
    except OSError:
        return out
    block: list[str] = []
    for line in text.splitlines() + [""]:
        stripped = line.strip()
        if stripped.startswith("Host "):
            if block and names.intersection(block):
                out.update(block)
            block = stripped[5:].split()
        elif not stripped or stripped.startswith("#"):
            continue
    return out


def alias_candidates(inv: dict) -> tuple[str, ...]:
    """一台机的 SSH 入口候选(按优先级)。

    为什么要有多个: 单位网的 tailnet 控制面依赖 um870 —— 它一关机, 单位几台 Mac
    就掉出 tailnet(2026-12-04 实测), 面板直读那一轮整批丢数据(热压力/卷用量
    都没了)。清单里登记的 lan_alias 是同网段的直连入口, 拿它兜底;
    连不通也只是"没采到", 不影响其余机器。

    顺序: access_name(主入口) → ssh_alias → lan_alias(直连兜底)。
    """
    out: list[str] = []

    def add(value):
        if isinstance(value, str) and value and value not in out:
            out.append(value)

    add(inv.get("access_name"))
    add(inv.get("ssh_alias"))
    lan = inv.get("lan_alias")
    if isinstance(lan, str):
        add(lan)
    elif isinstance(lan, (list, tuple)):
        for item in lan:
            add(item)
    return tuple(out)


def select_targets(inventory: dict, hosts: dict | None = None) -> list[tuple[str, tuple[str, ...]]]:
    """清单 + 采集状态 → [(host_id, ssh别名候选)]。

    只取有 SSH 入口的 Linux/macOS 机器; 采集状态里已判为 down 的不浪费一次 SSH。
    """
    aliases = fleet_aliases()
    out: list[tuple[str, tuple[str, ...]]] = []
    for hid, inv in (inventory or {}).items():
        if not isinstance(inv, dict):
            continue
        if inv.get("os") not in ("linux", "macos"):
            continue
        if inv.get("status") not in ("active", "optional"):
            continue
        candidates = alias_candidates(inv)
        if aliases is not None:
            candidates = tuple(a for a in candidates if a in aliases)
        if not candidates:
            continue                       # fleet ssh 配置里没有这个别名 ⇒ 解析不了
        row = (hosts or {}).get(hid)
        if isinstance(row, dict) and row.get("state") not in (None, "up"):
            continue
        out.append((hid, candidates))
    out.sort()
    return out[:MAX_TARGETS]


async def _probe_local(script: str) -> dict:
    """本机直读 —— 不绕 SSH 回环(自连要 6~10s, 见 local_aliases 的说明)。"""
    try:
        proc = await asyncio.create_subprocess_exec(
            "/bin/sh", "-s", stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    except OSError:
        return {}
    try:
        out, _ = await asyncio.wait_for(proc.communicate(script.encode()),
                                        timeout=SSH_RUN_TIMEOUT)
    except (asyncio.TimeoutError, OSError):
        proc.kill()
        return {}
    return parse_probe(out.decode("utf-8", "replace"))


async def _probe_one(aliases: tuple[str, ...], script: str, ssh_config: str | None) -> dict:
    """依次尝试候选别名 —— 第一个有结果的就返回。

    首选别名给足 SSH_RUN_TIMEOUT, 兜底别名(如同网段直连)短一些, 免得一台
    不可达的主机把整轮直读的预算吃光。
    """
    for index, alias in enumerate(aliases):
        if alias in local_aliases():
            data = await _probe_local(script)
            if data:
                return data
            continue
        timeout = SSH_RUN_TIMEOUT if index == 0 else FALLBACK_RUN_TIMEOUT
        argv = ["ssh", "-o", "BatchMode=yes",
                f"-o=ConnectTimeout={SSH_CONNECT_TIMEOUT}",
                "-o", "StrictHostKeyChecking=accept-new"]
        if ssh_config:
            argv += ["-F", ssh_config]
        argv += [alias, *REMOTE_PROBE_CMD]
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        except OSError:
            continue
        try:
            out, _ = await asyncio.wait_for(proc.communicate(script.encode()),
                                            timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            continue
        except OSError:
            continue
        data = parse_probe(out.decode("utf-8", "replace"))
        if data:
            return data
    return {}


async def fetch_direct(inventory: dict, hosts: dict | None = None, *,
                       force: bool = False, ssh_config: str | None = None,
                       budget: float = TOTAL_BUDGET_SECONDS) -> dict:
    """面板侧直读遥测(带缓存)。返回 {hosts: {hid: {metric: value}}, observed_at, ...}。

    超预算时**保留已完成的那部分**(不能因为最后一台慢就把前面的全丢掉),
    未完成的机器这一轮就是"没采到" —— 面板显示未采集, 不假装有值。
    """
    now = time.time()
    if not force and _cache["data"] is not None and now - _cache["at"] < CACHE_TTL_SECONDS:
        return _cache["data"]
    script = probe_script()
    targets = select_targets(inventory, hosts)
    empty = {"hosts": {}, "observed_at": now, "sampled": 0, "targets": len(targets),
             "source": "panel-direct"}
    if not script or not targets:
        _cache.update(at=now, data=empty)
        return empty
    semaphore = asyncio.Semaphore(CONCURRENCY)

    async def guarded(aliases: tuple[str, ...]) -> dict:
        async with semaphore:
            return await _probe_one(aliases, script, ssh_config)

    jobs = [(hid, asyncio.create_task(guarded(aliases))) for hid, aliases in targets]
    done, pending = await asyncio.wait([task for _hid, task in jobs], timeout=budget)
    for _hid, task in jobs:
        if task in pending:
            task.cancel()
    by_host: dict[str, dict] = {}
    for hid, task in jobs:
        if task not in done:
            continue
        try:
            value = task.result()
        except Exception:
            continue
        if isinstance(value, dict) and value:
            by_host[hid] = value
    payload = {"hosts": by_host, "observed_at": now, "sampled": len(by_host),
               "targets": len(targets), "source": "panel-direct"}
    _cache.update(at=now, data=payload)
    return payload


def last_result() -> dict:
    """最近一次直读结果(不触发 I/O)。给 HTTP 请求用 —— 直读是后台任务, 请求不等它。"""
    data = _cache["data"]
    if isinstance(data, dict):
        return data
    return {"hosts": {}, "observed_at": 0.0, "sampled": 0, "targets": 0,
            "source": "panel-direct"}
