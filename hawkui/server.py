#!/usr/bin/env python3
"""HawkUI-Fleet 后端 — 个人多机运维面板服务。

数据源(全部只读):
  - ~/.local/state/fleet-ops/state.json     采集器产出的实时快照(25 台机器)
  - ~/.local/state/fleet-ops/history.jsonl  指标历史序列
  - ~/.local/state/fleet-ops/alerts.json    fleet-ops 自带告警状态
  - tailscale status --json                 网络拓扑
  - ~/Project/fleet-ops/inventory/hosts.toml  机器清单 SSOT(ssh 别名/tailnet 名)
  - generated/nodes.json                  机器清单生成的节点类型和标签

自身状态只写 hawkui/ 目录(config.json),绝不污染 fleet-ops 的状态文件。

运行:  uv run server.py   (默认 http://localhost:3000)
"""

from __future__ import annotations

# ── Python 3.9 兼容 shim（2026-12-14）──────────────────────────────
# 备用机必须用 /usr/bin/python3（3.9，唯一在 macOS 应用防火墙入站白名单里的
# 解释器）才能绑 tailnet IP 让网关直连。而 3.9 没有 tomllib ⇒ 用 tomli 代替。
# 注入到 sys.modules 后，其它模块的 `import tomllib` 会拿到 tomli，
# 无需逐个改 domains.py / network.py 等文件。
import sys as _sys
try:
    import tomllib  # noqa: F401  (3.11+)
except ModuleNotFoundError:
    import tomli as _tomli
    _sys.modules["tomllib"] = _tomli


import asyncio
import base64
import fnmatch
import hashlib
import json
import math
import os
import re
import secrets
import shlex
import subprocess
import sys
import time
import tomllib
import platform as _pf
import urllib.parse
import urllib.request
from pathlib import Path

from aiohttp import web, WSMsgType

try:
    from .observation import host_status, is_stale, project_host, state_age, threshold_alerts, valid_epoch, passive_snapshot_coverage
    from .service_health import fetch_service_health
    from .network import cached_layer, fetch_network
    from . import domains as dom
    from . import direct as direct_mod
    from . import thresholds as thr
except ImportError:  # python server.py
    from observation import host_status, is_stale, project_host, state_age, threshold_alerts, valid_epoch, passive_snapshot_coverage
    from service_health import fetch_service_health
    from network import cached_layer, fetch_network
    import domains as dom
    import direct as direct_mod
    import thresholds as thr

HAWKUI_DIR = Path(__file__).resolve().parent
FLEET_STATE = Path.home() / ".local/state/fleet-ops"


def _ledger_ts_epoch(raw: str) -> float | None:
    from datetime import datetime, timezone
    s = (raw or "").strip()
    if not s:
        return None
    d = None
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        try:
            d = datetime.strptime(s, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.timestamp()


def _ledger_age_seconds(path: Path, now: float) -> int | None:
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return None
    lines = [ln for ln in text.splitlines() if ln.strip()]
    for line in reversed(lines[-50:]):
        m = re.search(r'"ts"\s*:\s*"([^"]+)"', line)
        if not m:
            continue
        epoch = _ledger_ts_epoch(m.group(1))
        if epoch is not None:
            return int(now - epoch)
    return None
_GUARD_SPECS = (
    ("com.local.fleet-net-heal", "net-heal.jsonl", 1200),
    ("com.local.fleet-tailscale-guard", "tailscale-guard.jsonl", 1200),
    ("com.local.fleet-guard-watchdog", "guard-watchdog.jsonl", 1800),
    ("com.local.fleet-task-audit", "task-audit.jsonl", 6000),
    ("com.local.fleet-service-probe", "service-probe.pid", 3600),
    ("com.genesis.grafana-backup", "grafana-backup/backup.jsonl", 108000),
)
_REMOTE_GUARDS_CACHE = {"at": 0.0, "data": None}
_REMOTE_GUARDS_TTL_S = 45

_REMOTE_GUARDS_PY = r"""
import datetime, json, os, re, subprocess, time
from pathlib import Path
labels = set()
try:
    r = subprocess.run(["launchctl", "list"], capture_output=True, text=True, timeout=5)
    for ln in (r.stdout or "").splitlines()[1:]:
        parts = ln.split()
        if len(parts) >= 3:
            labels.add(parts[-1])
except Exception:
    pass
base = Path.home() / ".local/state/fleet-ops"
def epoch_of(s):
    s = (s or "").strip()
    if not s:
        return None
    try:
        d = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        try:
            d = datetime.datetime.strptime(s, "%Y%m%dT%H%M%SZ").replace(tzinfo=datetime.timezone.utc)
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=datetime.timezone.utc)
    return d.timestamp()
def age_of(path, now):
    try:
        lines = [ln for ln in path.read_text(errors="replace").splitlines() if ln.strip()]
    except OSError:
        return None
    for ln in reversed(lines[-50:]):
        m = re.search(r'"ts"\s*:\s*"([^"]+)"', ln)
        if m:
            ep = epoch_of(m.group(1))
            if ep is not None:
                return int(now - ep)
    return None
now = time.time()
rows = [
    ("com.local.fleet-net-heal", age_of(base / "net-heal.jsonl", now)),
    ("com.local.fleet-tailscale-guard", age_of(base / "tailscale-guard.jsonl", now)),
    ("com.local.fleet-guard-watchdog", age_of(base / "guard-watchdog.jsonl", now)),
    ("com.local.fleet-task-audit", age_of(base / "task-audit.jsonl", now)),
    ("com.local.fleet-service-probe", None),
    ("com.genesis.grafana-backup", age_of(Path.home() / ".local/state/grafana-backup/backup.jsonl", now)),
]
out = {lb: {"running": lb in labels, "age_s": ag} for lb, ag in rows}
print(json.dumps(out))
"""


def _fetch_remote_guards_via_ssh(target: str, key_path: str, now_ts: float, ttl_s: float = _REMOTE_GUARDS_TTL_S):
    """从跑守护的主机经一次 SSH 批量读取 6 个守护的 running/age_s；失败返回 None。带 TTL 缓存防请求风暴。"""
    cache = _REMOTE_GUARDS_CACHE
    if cache["data"] is not None and 0 <= now_ts - cache["at"] < ttl_s:
        return cache["data"]
    import shlex
    cmd = [
        "ssh", "-F", "/dev/null", "-i", key_path,
        "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
        target, "python3 -c " + shlex.quote(_REMOTE_GUARDS_PY),
    ]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False, stdin=subprocess.DEVNULL)
        if p.returncode != 0 or not (p.stdout or "").strip():
            return None
        data = json.loads(p.stdout.strip().splitlines()[-1])
        if not isinstance(data, dict):
            return None
    except Exception:
        return None
    cache["at"] = now_ts
    cache["data"] = data
    return data

# hub 的 ssh 别名(告警操作转发目标; alerts.json 真源在 hub, 本机副本操作会被 rsync 覆盖)
HUB_ALIAS = ((Path.home() / ".config/fleet-ops/hub").read_text().strip()
             if (Path.home() / ".config/fleet-ops/hub").exists() else "mini")
INVENTORY_PATH = Path.home() / "Project/fleet-ops/inventory/hosts.toml"
FLEET_THRESHOLDS_PATH = Path.home() / "Project/fleet-ops/config/thresholds.toml"
WEB_DIR = HAWKUI_DIR / "web"
CONFIG_PATH = HAWKUI_DIR / "config.json"


DEFAULT_CONFIG = {
    "port": 3000,
    "service_health": {"cert_path": ""},
    "exec": {
        # 远程命令执行开关 + 授权 token + 白名单(前缀 glob)。三层防护缺一不可。
        "enabled": False,
        "token": "",
        "allow_patterns": [
            "uptime", "hostname", "df -h", "df *", "free -m", "free *",
            "top -l 1 *", "tail *", "head *", "ps *", "who", "date",
            "system_profiler *", "tailscale status", "du -sh *", "vm_stat*",
        ],
        "timeout_s": 30,
    },
    # 注意: 这里不再有 thresholds。
    # 告警阈值的唯一事实源是 fleet-ops 仓的 config/thresholds.toml(采集器正在用的那份),
    # 面板运行时从它派生 —— 见 read_threshold_rules()。
    # 2026-12-04 之前面板在 config.json 里另存了一份 thresholds 并自己判一遍,
    # 于是"面板阈值"与"hub 阈值"长期打架(面板显示 0 台命中, hub 同时有 10 条 firing)。
}

# ───────────────────────── 配置 ─────────────────────────


def read_threshold_rules() -> list[dict]:
    """阈值规则 —— 真源 config/thresholds.toml(采集器正在用的那份), 面板只读不改。"""
    try:
        return thr.flatten(thr.parse(FLEET_THRESHOLDS_PATH.read_text()))
    except OSError:
        return []


def read_thresholds_raw() -> dict:
    """thresholds.toml 原文解析结果 —— 需要非数值档位时用(如 [egress].primary_gw)。"""
    try:
        return thr.parse(FLEET_THRESHOLDS_PATH.read_text())
    except OSError:
        return {}


def fleet_ssh_config() -> str | None:
    """面板直读用的 fleet ssh 配置 —— 机器别名只在那份生成配置里。

    家机的 ~/.ssh/config 只有云端 VPS 别名(带 ProxyCommand 的老配置),
    两者合并要靠 Include, 这里不碰用户配置, 直接用生成的那份。
    """
    p = HAWKUI_DIR.parent / "generated/ssh_config.fleet"
    return str(p) if p.exists() else None


# 容量预测只吃容量序列(根盘 + 外置卷), 别把整份历史搬进内存
FORECAST_METRICS = ("disk_used_pct",)


def history_index(rows: list[dict]) -> dict:
    """history.jsonl 记录 → {host_id: {metric: [(ts, value)]}}(只保留容量序列)。"""
    out: dict = {}
    for rec in rows or ():
        ts = rec.get("ts")
        if isinstance(ts, bool) or not isinstance(ts, (int, float)):
            continue
        for hid, payload in rec.items():
            if hid == "ts" or not isinstance(payload, dict):
                continue
            for metric, value in payload.items():
                if metric not in FORECAST_METRICS and not (
                        metric.startswith("vol_") and metric.endswith("_used_pct")):
                    continue
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    continue
                out.setdefault(hid, {}).setdefault(metric, []).append((ts, float(value)))
    return out


def load_config() -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))  # deep copy
    if CONFIG_PATH.exists():
        try:
            saved = json.loads(CONFIG_PATH.read_text())
            for k, v in saved.items():
                if k == "thresholds":
                    # 旧的本机阈值表: 已不是事实源(SSOT 收敛), 忽略而不是沿用
                    continue
                if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                    cfg[k].update(v)
                else:
                    cfg[k] = v
        except (json.JSONDecodeError, OSError):
            pass
    if not cfg["exec"]["token"]:
        cfg["exec"]["token"] = secrets.token_hex(16)
    # 阈值是派生值, 不回写 config.json —— 写回去就又成了第二份能改的副本。
    cfg["thresholds"] = read_threshold_rules()
    CONFIG_PATH.write_text(
        json.dumps({k: v for k, v in cfg.items() if k != "thresholds"},
                   ensure_ascii=False, indent=2))
    return cfg


CONFIG = json.loads(json.dumps(DEFAULT_CONFIG))  # import 无配置写入；make_app 初始化。

# ───────────────────────── fleet-ops 数据读取 ─────────────────────────

_cache: dict = {"state_mtime": 0.0, "state": None, "state_error": None}


def read_state() -> dict:
    """读已验证的 state.json；失败时保留 last-good 并提供显式状态。"""
    p = FLEET_STATE / "state.json"
    try:
        mtime = p.stat().st_mtime
    except OSError:
        _cache["state_error"] = "unavailable"
        return _cache["state"] or {"ts": 0, "hosts": {}}
    if mtime != _cache["state_mtime"] or _cache["state"] is None or _cache.get("state_error") is not None:
        try:
            candidate = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(candidate, dict) or not isinstance(candidate.get("hosts"), dict) or not candidate["hosts"] or any(
                not isinstance(host_id, str)
                or not isinstance(host, dict)
                or (host.get("breaches") is not None and not isinstance(host.get("breaches"), dict))
                for host_id, host in candidate["hosts"].items()
            ):
                raise ValueError("invalid_snapshot_shape")
            # Reuse the same strict chronology as the observation projection. Comparing a
            # large JSON integer before a float conversion also avoids OverflowError.
            if not valid_epoch(candidate.get("ts"), time.time()):
                raise ValueError("invalid_snapshot_timestamp")
            if candidate.get("selected_host_ids") is not None and not isinstance(candidate.get("selected_host_ids"), list):
                raise ValueError("invalid_snapshot_selected_hosts")
            # NaN / Infinity 能被 json.loads 读进来，但 json.dumps 会原样吐回去 ——
            # 那不是合法 JSON，浏览器端 JSON.parse 会整份快照解析失败。
            # 因此要求整份快照可严格序列化（allow_nan=False 遇到非有限数值即抛 ValueError）。
            json.dumps(candidate, allow_nan=False)
            _cache["state"] = candidate
            _cache["state_mtime"] = mtime
            _cache["state_error"] = None
        except (UnicodeDecodeError, json.JSONDecodeError, OSError, ValueError):
            _cache["state_error"] = "invalid_snapshot"
    # An unchanged cache can become temporally invalid after a clock correction.
    # Retain it as historical input, but revalidate on the next read before trusting it.
    if _cache["state"] is not None and not valid_epoch(_cache["state"].get("ts"), time.time()):
        _cache["state_error"] = _cache["state_error"] or "invalid_snapshot"
    return _cache["state"] or {"ts": 0, "hosts": {}}


def read_history(hours: float = 12) -> list[dict]:
    """读 history.jsonl 中近 N 小时的记录。"""
    cutoff = time.time() - hours * 3600
    out = []
    try:
        with open(FLEET_STATE / "history.jsonl") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if rec.get("ts", 0) >= cutoff:
                    out.append(rec)
    except OSError:
        pass
    return out


# ── 全舰队趋势聚合（只读） ──
# history.jsonl 每行形如 {"ts": ..., "<host_id>": {metric: value, ...}}。
# 注意历史文件**不含** net_tx_kbps —— 只报有样本的指标，
# 缺失项通过 unavailable_metrics 显式声明，避免前端画出一条永远是空的曲线。
# (disk_used_pct 自 2026-12-04 起进历史, 已从本列表移除)
FLEET_TREND_METRICS = ("cpu_used_pct", "mem_used_pct", "load_per_core", "net_rx_kbps")
FLEET_TREND_UNAVAILABLE = ("net_tx_kbps",)
_FLEET_TREND_CACHE = {"at": 0.0, "hours": None, "data": None}


def _percentile(values, q):
    """线性插值分位数；空输入返回 None。values 必须已排序。"""
    if not values:
        return None
    if len(values) == 1:
        return values[0]
    pos = (len(values) - 1) * q
    low = math.floor(pos)
    high = math.ceil(pos)
    if low == high:
        return values[low]
    return values[low] + (values[high] - values[low]) * (pos - low)


def build_fleet_trend(hours: float = 24) -> dict:
    """全舰队历史聚合（只读）。按每个采样时刻对全机群做 p50/p95/max。"""
    records = read_history(hours=hours)
    ts: list[float] = []
    sampled: list[int] = []
    series = {m: {"p50": [], "p95": [], "max": []} for m in FLEET_TREND_METRICS}
    worst: dict[str, dict] = {}
    for rec in records:
        ts.append(rec.get("ts", 0))
        hosts = {k: v for k, v in rec.items() if k != "ts" and isinstance(v, dict)}
        sampled.append(len(hosts))
        for metric in FLEET_TREND_METRICS:
            values = []
            best = None
            for host_id, payload in hosts.items():
                raw = payload.get(metric)
                if not isinstance(raw, (int, float)) or isinstance(raw, bool):
                    continue
                values.append(float(raw))
                if best is None or raw > best[1]:
                    best = (host_id, float(raw))
            ordered = sorted(values)
            series[metric]["p50"].append(_percentile(ordered, 0.5))
            series[metric]["p95"].append(_percentile(ordered, 0.95))
            series[metric]["max"].append(ordered[-1] if ordered else None)
            if best is not None:
                current = worst.get(metric)
                if current is None or best[1] > current["value"]:
                    worst[metric] = {"id": best[0], "value": best[1], "ts": rec.get("ts", 0)}
    trend = {
        "type": "fleet_trend",
        "hours": hours,
        "ts": ts,
        "sampled": sampled,
        "sample_count": len(records),
        "worst": worst,
        "unavailable_metrics": list(FLEET_TREND_UNAVAILABLE),
    }
    for metric in FLEET_TREND_METRICS:
        trend[metric] = series[metric]
    return trend


def fleet_trend_cached(hours: float, ttl: float = 60.0) -> dict:
    """带 TTL 的只读缓存，避免高频重算历史聚合。"""
    now = time.time()
    cache = _FLEET_TREND_CACHE
    if cache["data"] is not None and cache["hours"] == hours and now - cache["at"] < ttl:
        return cache["data"]
    data = build_fleet_trend(hours=hours)
    cache.update({"at": now, "hours": hours, "data": data})
    return data


def read_fleet_alerts() -> dict:
    try:
        return json.loads((FLEET_STATE / "alerts.json").read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def load_inventory() -> dict:
    """inventory hosts.toml → {host_id: {ssh_alias, tailnet_name, ...}}。"""
    out = {}
    try:
        data = tomllib.loads(INVENTORY_PATH.read_text())
        for h in data.get("host", []):
            hid = h.get("id")
            if hid:
                out[hid] = h
    except (OSError, tomllib.TOMLDecodeError):
        pass
    return out


INVENTORY = load_inventory()


# ───────────────────────── 故障分层 ─────────────────────────
# 与采集器告警同一口径(config/thresholds.toml [reach].confirm):
# 连续失败未达 confirm ⇒ 单轮采样失败, 只是"抖动", 不叫故障; 达 confirm ⇒ 真实故障。
# 分层判定放在服务端, 前端不二次推断 —— 避免客户端/服务端两套标准。

# ⚠⚠⚥ relay_unreachable(节点在线但数据面不通, 台账 §0.73)也是**够不着** ⇒ ⇒ 必须算故障
#   ⇒ ⇒ 不许漏在 UNREACHABLE_STATUSES 外面 ⇒ ⇒ 否则它会被算成 "ok"。
UNREACHABLE_STATUSES = ("down", "noaccess", "timeout", "relay_unreachable")


def reach_confirm() -> int:
    """连续失败几轮才算故障(真源: fleet-ops config/thresholds.toml [reach].confirm)。"""
    try:
        data = tomllib.loads(FLEET_THRESHOLDS_PATH.read_text())
        value = int(data.get("reach", {}).get("confirm", 2))
    except (OSError, ValueError, TypeError, tomllib.TOMLDecodeError):
        return 2
    return value if value >= 1 else 2


def ssh_provisioned(hid: str) -> bool:
    """清单是否声明了这台机器的 SSH 入口(ssh_alias 或 ssh_user)。

    生成器生成 ssh_config.fleet 时用的是同一判据(tools/inventory_gen.py):
    清单没给入口 ⇒ 这台机器按契约就不该被 SSH 采集。
    采集器若仍去连它(退化到 access_name/id 或手写 ssh config), 那是采集侧偏差,
    不是机器故障 —— 面板据此把它呈现为"按清单不采集"。
    """
    inv = INVENTORY.get(hid) or {}
    return bool(inv.get("ssh_alias") or inv.get("ssh_user"))


def fault_layer(host: dict, expected_offline: bool, ssh_entry: bool, confirm: int) -> str:
    """把"当前状态"翻译成"这一状态值不值得叫故障"。

    expected      —— 清单显式声明预期离线(长期关机/端口未开放), 不可达属预期, 不作故障
    not_collected —— 清单未声明 SSH 入口: 机器在, 但按契约不采集, 不可达不是故障
    transient     —— 本轮刚失败、连续失败轮数未达 confirm: 单次采样失败, 不足以判定故障
    fault         —— 连续失败达 confirm, 或指标越线(crit/warn): 真实故障
    ok            —— 其余
    """
    status = host.get("status")
    if status in ("down", "noaccess", "timeout"):
        if expected_offline:
            return "expected"
        if not ssh_entry:
            return "not_collected"
        fails = host.get("fails")
        fails = fails if isinstance(fails, int) and not isinstance(fails, bool) else 0
        return "transient" if fails < max(1, confirm) else "fault"
    if status in ("crit", "warn"):
        return "fault"
    return "ok"


def load_node_types(path: Path) -> tuple[dict[str, str], dict[str, list[str]]]:
    """加载同一次生成的类型表和逐机配置，兼容旧版投影。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, {}
    if not isinstance(data, dict):
        return {}, {}
    labels = data.get("node_type_labels")
    nodes = data.get("nodes")
    if not isinstance(labels, dict) or not isinstance(nodes, list):
        return {}, {}
    labels = {
        key: label for key, label in labels.items()
        if re.fullmatch(r"[a-z][a-z0-9-]*", key) and key not in ("all", "unclassified")
        and isinstance(label, str) and label.strip()
    }
    by_host = {}
    for node in nodes:
        if not isinstance(node, dict):
            continue
        host_id = node.get("id")
        types = node.get("node_types")
        if isinstance(host_id, str) and isinstance(types, list):
            by_host[host_id] = list(dict.fromkeys(
                key for key in types if isinstance(key, str) and key in labels
            ))
    return labels, by_host


NODE_TYPE_LABELS, NODE_TYPES_BY_HOST = load_node_types(HAWKUI_DIR.parent / "generated/nodes.json")


def _load_ssh_config_hosts() -> set:
    """解析本机 ~/.ssh/config 的 Host 条目,用于别名回退(inventory 的 ssh_alias 以 hub 为约定)。"""
    hosts: set = set()
    try:
        for line in (Path.home() / ".ssh/config").read_text().splitlines():
            line = line.strip()
            if line.lower().startswith(("host ", "host\t")) and "*" not in line:
                hosts.update(line.split()[1:])
    except OSError:
        pass
    return hosts


SSH_CONFIG_HOSTS = _load_ssh_config_hosts()


def resolve_ssh_alias(hid: str) -> str:
    """ssh_alias 优先;本机 config 无此别名时回退 inventory.aliases(本机可解析的那个)。"""
    inv = INVENTORY.get(hid) or {}
    alias = inv.get("ssh_alias", "")
    if alias and alias in SSH_CONFIG_HOSTS:
        return alias
    for a in inv.get("aliases", []):
        if a in SSH_CONFIG_HOSTS:
            return a
    return alias

# ───────────────────────── 告警引擎 ─────────────────────────


def evaluate_thresholds() -> list[dict]:
    """面板的"阈值命中"视图 —— 判定来自 hub, 面板只做投影。

    2026-12-04 SSOT 收敛: 旧实现拿面板本机 config.json 的私有阈值表 + history.jsonl
    自己判一遍, 与 hub 的真实 firing 长期打架(面板"0 台命中" vs hub 10 条 firing)。
    现在只投影 hub 判完的告警: check → 指标维度, 阈值数值取同一份 config/thresholds.toml。
    函数名保留: 它仍是 build_snapshot 里 custom_alerts 的唯一入口(契约测试按名注入)。
    """
    return thr.project_firing(read_fleet_alerts(), CONFIG.get("thresholds", []),
                              read_state().get("hosts", {}))


def build_snapshot() -> dict:
    state = read_state()
    state_error = _cache.get("state_error")
    now = time.time()
    age = state_age(state, now)
    # Preserve the distinction between an invalid observation and ordinary stale history,
    # including a clock change between read_state() and this projection.
    if not valid_epoch(state.get("ts"), now):
        state_error = state_error or "invalid_snapshot"
    confirm = reach_confirm()
    hosts = {}
    for hid, h in state.get("hosts", {}).items():
        projected = project_host(hid, h, state, now)
        # 清单显式声明"预期离线"的机器(长期关机/端口未开放)——
        # 其不可达属预期状态, 不应与真实故障混为一谈(见 inventory expected_offline)。
        expected_offline = bool(INVENTORY.get(hid, {}).get("expected_offline"))
        ssh_entry = ssh_provisioned(hid)
        hosts[hid] = {
            **projected,
            "access_name": INVENTORY.get(hid, {}).get("access_name", h.get("access_name")),
            "display_name": INVENTORY.get(hid, {}).get("display_name", h.get("display_name")),
            "ssh_alias": resolve_ssh_alias(hid),
            "node_types": NODE_TYPES_BY_HOST.get(hid, []),
            "expected_offline": expected_offline,
            # 清单是否声明了 SSH 入口 —— 判据与 ssh_config 生成器一致
            "ssh_provisioned": ssh_entry,
            # 故障分层: expected / not_collected / transient / fault / ok —— 前端直接用, 不二次推断
            "fault_layer": fault_layer(projected, expected_offline, ssh_entry, confirm),
        }
    return {
        "type": "snapshot",
        "ts": state["ts"] if valid_epoch(state.get("ts"), now) else None,
        "collector": state.get("collector", ""),
        "age_s": round(age, 1) if age is not None else None,
        "stale_after_s": 15 * 60,
        "stale": state_error is not None or is_stale(state, now),
        "data_state": "UNKNOWN" if state_error else "KNOWN",
        "state_error": state_error,
        "passive_coverage": passive_snapshot_coverage(state, hosts, INVENTORY, now, state_error),
        "collection_scope": state.get("collection_scope", "unknown"),
        "selected_host_ids": state.get("selected_host_ids", []),
        "node_type_labels": NODE_TYPE_LABELS,
        "hosts": hosts,
        "fleet_alerts": read_fleet_alerts(),
        "custom_alerts": evaluate_thresholds(),
        "thresholds": CONFIG["thresholds"],
        "reach_confirm": confirm,
    }


# ───────────────────────── tailscale 拓扑 ─────────────────────────

_topo_cache: dict = {"at": 0.0, "data": None}


async def build_topology() -> dict:
    now = time.time()
    if _topo_cache["data"] is not None and now - _topo_cache["at"] < 60:
        return _topo_cache["data"]
    peers, self_info = {}, {}
    # tailnet 事实的可信度: 真的 `tailscale status --json` 一定带 Self。
    # 拿不到自机信息 = 这份输出不可用 —— "读不到 ≠ 没有" ⇒ peer 数必须显式 unknown,
    # 不许折成 0(0 peer 会被读成"tailnet 上没人", 与事实相反)。
    tailnet_state, tailnet_reason = "unavailable", ""
    try:
        proc = await asyncio.create_subprocess_exec(
            "tailscale", "status", "--json",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=15)
        data = json.loads(out.decode() or "{}")
        peers = data.get("Peer") or {}
        self_info = data.get("Self") or {}
        if self_info:
            tailnet_state = "ok"
        else:
            tailnet_reason = "tailscale 未返回自机信息(本机不在 tailnet 上或输出不完整)"
    except (OSError, json.JSONDecodeError, asyncio.TimeoutError) as exc:
        tailnet_reason = "tailscale 不可用(%s)" % type(exc).__name__

    # fleet 机器 → tailnet peer 匹配(tailnet_name / tailnet_ip / 直接从 state.json 读)
    def match_peer(inv: dict) -> dict | None:
        tn, tip = inv.get("tailnet_name", ""), inv.get("tailnet_ip", "")
        for p in peers.values():
            if tn and p.get("DNSName", "").rstrip(".") == tn:
                return p
            if tip and tip in (p.get("TailscaleIPs") or []):
                return p
        # 回退：尝试用 state.json 中的 probe 信息匹配
        h = state.get("hosts", {}).get(inv.get("id", ""), {})
        if h.get("v6_addr"):
            for p in peers.values():
                if h["v6_addr"] in (p.get("TailscaleIPs") or []):
                    return p
        return None

    state = read_state()
    nodes, links, matched = [], [], set()
    self_dns = (self_info.get("DNSName") or "").rstrip(".")
    self_host = self_info.get("HostName") or ""
    # 为什么两边都要非空才比: tailscale 不可用时 self_info 是空的, 旧实现拿 "" == ""
    # 去比 tailnet_name ⇒ 清单里第一个"没有 tailnet 名"的主机被误判成 hub
    # (实测曾把 hub 认成 nas)。没有自机证据 ⇒ 不猜, 回退到约定的 control-01。
    self_id = next((hid for hid, inv in INVENTORY.items()
                    if (self_dns and (inv.get("tailnet_name") or "").rstrip(".") == self_dns)
                    or (self_host and self_host in (inv.get("aliases") or []))), None)
    hub_id = self_id or "control-01"

    for hid, inv in INVENTORY.items():
        p = match_peer(inv)
        h = state.get("hosts", {}).get(hid, {})
        projected = project_host(hid, h, state, now)
        nodes.append({
            **projected,
            "id": hid, "name": inv.get("display_name") or inv.get("access_name") or hid,
            "access_name": inv.get("access_name"), "display_name": inv.get("display_name"),
            "zone": inv.get("zone", h.get("zone", "?")),
            "tier": inv.get("tier", h.get("tier", "?")), "role": inv.get("role", ""),
            # LAN 地址: 让拓扑能从"哪条网段/哪个网关"看机器, 与网络设施层接上
            "lan_ips": [ip for ip in ([inv.get("lan_ip")] + list(inv.get("lan_ips") or [])) if ip],
            "status": projected["status"],
            "on_tailnet": p is not None,
            "online": bool(p.get("Online")) if p else None,
            "peer_rx": p.get("RxBytes", 0) if p else 0,
            "peer_tx": p.get("TxBytes", 0) if p else 0,
        })
        if p:
            matched.add(p.get("PublicKey") or p.get("HostName"))
            if hid != hub_id:
                links.append({"source": hub_id, "target": hid,
                              "relay": (p.get("Relay") or "direct") if p.get("Relay") != "" else "direct"})
    # tailnet 里存在但 fleet 未纳管的 peer(灰色挂到 hub)
    for p in peers.values():
        key = p.get("PublicKey") or p.get("HostName")
        if key not in matched:
            nid = p.get("HostName", key or "?")
            nodes.append({"id": nid, "name": nid, "zone": "unmanaged", "tier": "?",
                          "role": "unmanaged", "status": "unknown", "on_tailnet": True,
                          "online": bool(p.get("Online")), "peer_rx": p.get("RxBytes", 0),
                          "peer_tx": p.get("TxBytes", 0)})
            links.append({"source": hub_id, "target": nid, "relay": p.get("Relay") or "direct"})

    topo = {"type": "topology", "hub": hub_id, "nodes": nodes, "links": links,
            "tailnet_peers": len(peers) if tailnet_state == "ok" else None,
            "tailnet_state": tailnet_state, "reason": tailnet_reason, "ts": now}
    _topo_cache.update(at=now, data=topo)
    return topo


# ───────────────────────── WebSocket 推送 ─────────────────────────

ws_clients: set = set()
_last_alert_sig: str = ""


async def broadcast(msg: dict):
    dead = []
    for ws in ws_clients:
        try:
            await ws.send_str(json.dumps(msg, ensure_ascii=False))
        except ConnectionResetError:
            dead.append(ws)
    for ws in dead:
        ws_clients.discard(ws)


# 现场层采集一次要 20~25s(4 次 SSH 到中枢 + 已知网段批量 ping), 是全机队最慢的一步。
# 全局只允许一个在跑: 请求路径与后台预热循环共用 ensure_network_layer() 这一个入口,
# 谁先到谁跑, 后到的复用同一个在途任务 —— 绝不并发叠两轮 SSH 打中枢。
_net_fetch_task = None


async def _collect_network_layer() -> None:
    """采一次现场层。异常吞掉: 采集失败在 UI 上表现为"尚未采集", 不该打挂预热循环。"""
    try:
        await fetch_network(HUB_ALIAS, INVENTORY)
    except Exception:
        pass


def ensure_network_layer():
    """确保有且只有一个现场层采集在跑 —— 立即返回, 绝不等待。

    请求路径绝不等它(等就是 25s 的白屏); 缓存空时明说"尚未采集",
    同时保证确实有人在采, 下一个请求/下一轮预热就能读到。
    """
    global _net_fetch_task
    task = _net_fetch_task
    if task is not None and not task.done():
        return task
    try:
        task = asyncio.get_running_loop().create_task(_collect_network_layer())
    except RuntimeError:
        return None          # 没有运行中的事件循环 ⇒ 预热循环会补上
    _net_fetch_task = task
    return task


async def observation_warm_loop(interval: float = 45.0):
    """观察面后台预热: 网络现场层 + 面板直读遥测。

    这两样都要 SSH 远端(现场层一次 20s+, 直读二十几台几秒), 放在 HTTP 请求里
    会让"观察"页签等半天 ⇒ 后台周期刷新, 请求只读缓存(缓存里没有就是"未采集",
    不假装有值)。直读自身有 180s TTL, 现场层有 120s TTL, 这里每 60s 叫一次即可。
    """
    while True:
        task = ensure_network_layer()
        if task is not None:
            try:
                await asyncio.shield(task)   # 等这一轮采完再计周期
            except Exception:
                pass
        try:
            await direct_mod.fetch_direct(
                INVENTORY, (read_state().get("hosts") or {}),
                ssh_config=fleet_ssh_config())
        except Exception:
            pass
        await asyncio.sleep(interval)


async def watcher_loop():
    """1s 轮询 state.json mtime;变化即广播快照(<2s 刷新硬指标)。告警状态变化也推。"""
    global _last_alert_sig
    last_mtime = 0.0
    last_broadcast_signature = None
    last_broadcast_check = 0.0
    last_health = 0.0
    while True:
        try:
            mtime = (FLEET_STATE / "state.json").stat().st_mtime
        except OSError:
            mtime = 0.0
        now = time.time()
        # 自报健康: 每 60s 写一次心跳文件, 让 fleet heartbeat 体系能盯住面板自身(mtime 即心跳)
        if now - last_health >= 60:
            last_health = now
            try:
                (CONFIG_PATH.parent / "health.json").write_text(
                    json.dumps({"ts": now, "pid": os.getpid()}))
            except OSError:
                pass
        state_error = _cache.get("state_error")
        if mtime != last_mtime or state_error is not None or now - last_broadcast_check >= 5:
            last_broadcast_check = now
            last_mtime = mtime
            try:
                snap = build_snapshot()
                # 去重哈希忽略派生时龄（每轮随 now 变化的字段）：
                # 顶层 age_* 之外, 还要剥掉每台主机的 observation_age_s / attempt_age_s,
                # 否则 5s 周期重查会让签名永远不同 ⇒ 全量快照每 5s 广播一次。
                def _strip_derived_ages(payload):
                    if isinstance(payload, dict):
                        return {k: _strip_derived_ages(v) for k, v in payload.items()
                                if k not in ("age_s", "age_seconds", "watcher_updated_at",
                                             "observation_age_s", "attempt_age_s")}
                    if isinstance(payload, list):
                        return [_strip_derived_ages(item) for item in payload]
                    return payload

                signature_payload = json.dumps(_strip_derived_ages(snap), sort_keys=True, separators=(",", ":"))
                signature = hashlib.sha256(signature_payload.encode()).hexdigest()
                if signature != last_broadcast_signature:
                    last_broadcast_signature = signature
                    await broadcast(snap)
                sig = json.dumps(sorted(
                    (a["host"], a["metric"], a["severity"]) for a in snap["custom_alerts"])) if snap.get("data_state") == "KNOWN" else None
                if sig is not None and sig != _last_alert_sig:
                    _last_alert_sig = sig
                    await broadcast({"type": "alerts", "custom_alerts": snap["custom_alerts"]})
            except Exception as error:
                print(f"snapshot refresh failed: {type(error).__name__}", file=sys.stderr)
        await asyncio.sleep(1)


# ───────────────────────── HTTP handlers ─────────────────────────


async def h_overview(request):
    return web.json_response(build_snapshot())


# ---------- 运维中枢：聚合 Prometheus / 服务覆盖 / 守护状态 ----------

# 数据源：MBP 本机用 127.0.0.1；其他节点（如 unit-ops-01）指向 MBP 的 tailnet 地址
import os as _os
import platform as _pf2
_IS_MAC = _pf2.system() == "Darwin"
PROM = _os.environ.get("FLEET_PROM_URL") or ("http://127.0.0.1:9091" if _IS_MAC else "http://100.68.80.44:9091")
PROBE = _os.environ.get("FLEET_PROBE_URL") or ("http://127.0.0.1:9200" if _IS_MAC else "http://100.68.80.44:9200")

product_probe_reader_key = web.AppKey("product_probe_reader", object)
PRODUCT_ENTRIES_ENABLED_KEY = web.AppKey("product_entries_enabled", bool)
_PRODUCT_REQUEST_BOUNDARY_KEY = web.AppKey("product_request_boundary", object)
_EFFECTIVE_HAWKUI_PORT_KEY = web.AppKey("effective_hawkui_port", int)


def _prom_auth() -> str | None:
    """读 Prometheus basic auth 凭据（文件优先，环境变量兜底），绝不把凭据硬编码入库。"""
    pw = None
    try:
        pw = (Path.home() / ".config/genesis" / "prometheus-admin-password.txt").read_text().strip()
    except Exception:
        pass
    u = _os.environ.get("FLEET_PROM_USER") or "admin"
    pw = _os.environ.get("FLEET_PROM_PASS") or pw
    if not pw:
        return None
    return "Basic " + base64.b64encode(f"{u}:{pw}".encode()).decode()


def _prom_headers(url: str) -> dict:
    """仅当目标 netloc 与 Prometheus 完全一致时附加认证头，防密码外泄给其他端点。"""
    if urllib.parse.urlparse(url).netloc == urllib.parse.urlparse(PROM).netloc:
        auth = _prom_auth()
        if auth:
            return {"Authorization": auth}
    return {}


def _http_json(url: str, timeout: float = 6.0):
    """极简 HTTP GET（标准库，避免引入新依赖）"""
    import urllib.request
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(urllib.request.Request(url, headers=_prom_headers(url)), timeout=timeout) as r:
            return json.loads(r.read().decode())
    except Exception:
        return None


def _dep_http_status(url: str, timeout: float = 5) -> int | None:
    import urllib.request
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(urllib.request.Request(url, headers=_prom_headers(url)), timeout=timeout) as r:
            return r.status
    except Exception as e:
        return getattr(e, "code", None)


def _http_status(url: str, timeout: float = 6.0, allowed_host: str | None = None):
    import urllib.request
    if allowed_host is None or urllib.parse.urlparse(url).hostname != allowed_host:
        return None
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(url, timeout=timeout) as response:
            return response.status if response.geturl() == url else None
    except urllib.error.HTTPError as response:
        if response.geturl() != url or 300 <= response.code < 400:
            return None
        return response.code
    except Exception:
        return None


def _http_text(url: str, timeout: float = 6.0):
    import urllib.request
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as response:
            return response.read().decode()
    except Exception:
        return None


def _catalog_request_blocked(request) -> bool:
    try:
        remote = request.remote
        peername = request.transport.get_extra_info("peername") if request.transport else None
        peer_ip = peername[0] if isinstance(peername, tuple) and peername else None
        if remote not in {"127.0.0.1", "::1"} or peer_ip != remote or peer_ip not in {"127.0.0.1", "::1"}:
            return True
        authority = urllib.parse.urlsplit(f"http://{request.host}")
        return authority.hostname not in {"127.0.0.1", "localhost", "::1"} or (authority.port is not None and not 0 < authority.port < 65536) or bool(authority.username or authority.password or authority.path or authority.query or authority.fragment)
    except (IndexError, ValueError):
        return True


def _product_entry_probes(status_reader, overrides=None, hawkui_port=None) -> dict[str, dict]:
    import time

    now = time.time()
    probes = {}
    overrides = overrides or {}
    for entry_id, url, expected_host, allowed_ports in (
        ("hawkui", f"http://127.0.0.1:{hawkui_port or CONFIG['port']}/", "127.0.0.1", {str(hawkui_port or CONFIG['port'])}),
        ("grafana-local", "http://127.0.0.1:3300/api/health", "127.0.0.1", {"3300"}),
        ("prometheus", "http://127.0.0.1:9091/-/healthy", "127.0.0.1", {"9091"}),
    ):
        if entry_id in overrides:
            probes[entry_id] = {**overrides[entry_id], "observed_at": None}
            continue
        if urllib.parse.urlparse(url).scheme != "http" or urllib.parse.urlparse(url).hostname != expected_host or (urllib.parse.urlparse(url).port is not None and str(urllib.parse.urlparse(url).port) not in allowed_ports):
            probes[entry_id] = {"state": "UNKNOWN", "observed_at": None, "reason": "entry_endpoint_mismatch"}
            continue
        try:
            status = status_reader(url, allowed_host=expected_host)
        except Exception:
            status = None
        if not isinstance(status, int) or isinstance(status, bool) or status < 100 or status > 599:
            probes[entry_id] = {"state": "UNKNOWN", "observed_at": None, "reason": "malformed"}
        else:
            probes[entry_id] = {
                "state": "KNOWN" if status in (200, 401, 403) else "UNAVAILABLE",
                "observed_at": now,
                "reason": "auth_required" if status in (401, 403) else None if status == 200 else "probe_failed",
            }
    return probes


async def h_product_entries(request):
    import asyncio
    import time
    if __package__:
        from .product_entries import project_catalog
    else:
        from product_entries import project_catalog

    if request.query_string or request.app[_PRODUCT_REQUEST_BOUNDARY_KEY](request):
        raise web.HTTPForbidden()
    status_reader = request.app[product_probe_reader_key]
    if request.app[PRODUCT_ENTRIES_ENABLED_KEY]:
        overrides = {}
        request_host = urllib.parse.urlparse("http://" + request.host).hostname or ""
        try:
            authority = request.host.rsplit(":", 1)
            request_port = authority[1] if len(authority) == 2 else str(CONFIG["port"])
        except (IndexError, ValueError):
            request_port = ""
        effective_port = request.app[_EFFECTIVE_HAWKUI_PORT_KEY]
        if request_host in {"127.0.0.1", "localhost"} and request_port != str(effective_port):
            overrides["hawkui"] = {"state": "UNKNOWN", "reason": "listener_port_mismatch"}
        probe_reader = lambda url, **kwargs: status_reader(url, **kwargs)
        if request.host.rsplit(":", 1)[0] not in {"127.0.0.1", "localhost"}:
            overrides.update({"hawkui": {"state": "UNKNOWN", "reason": "host_untrusted"}, "grafana-local": {"state": "UNKNOWN", "reason": "host_untrusted"}, "prometheus": {"state": "UNKNOWN", "reason": "host_untrusted"}})
        probes = await asyncio.get_running_loop().run_in_executor(None, _product_entry_probes, probe_reader, overrides, effective_port)
    else:
        probes = {}
    return web.json_response(
        project_catalog(Path(__file__).resolve().parents[1] / "config" / "product-entrypoints.json", probes, time.time()),
        headers={"Cache-Control": "no-store"},
    )


async def h_ops_center(request):
    """运维中枢总览：把已建能力聚合成一页"""
    def provider_state(payload, collection_key):
        if not isinstance(payload, dict) or payload.get("status") != "success":
            return "UNKNOWN", None
        data = payload.get("data")
        values = data.get(collection_key) if isinstance(data, dict) else None
        if not isinstance(values, list):
            return "UNKNOWN", None
        if any(not isinstance(item, dict) for item in values):
            return "UNKNOWN", None
        return values

    import asyncio

    def fetch_prom():
        return _http_json(f"{PROM}/api/v1/query?query=" + urllib.parse.quote(
            "sum(up{job=\"node-exporter-fleet\"})"))

    def fetch_targets():
        return _http_json(f"{PROM}/api/v1/targets")

    def fetch_rules():
        return _http_json(f"{PROM}/api/v1/rules")

    def fetch_probe_text(url: str):
        return _http_text(url)

    loop = asyncio.get_event_loop()
    targets, rules, probe_text = await asyncio.gather(
        loop.run_in_executor(None, fetch_targets),
        loop.run_in_executor(None, fetch_rules),
        loop.run_in_executor(None, fetch_probe_text, f"{PROBE}/metrics"),
    )

    tg = provider_state(targets, "activeTargets")
    target_state = "UNKNOWN" if tg is None else "NORMAL"
    target_fields_valid = target_state != "UNKNOWN" and all(
        isinstance(t, dict)
        and isinstance(t.get("health"), str) and t.get("health") in {"up", "down", "unknown"}
        and (t.get("labels") is None or isinstance(t.get("labels"), dict))
        and (t.get("labels") is None or isinstance(t["labels"].get("instance"), (str, type(None))))
        and isinstance(t.get("scrapeUrl"), (str, type(None)))
        for t in tg
    )
    if not target_fields_valid:
        target_state, tg = "UNKNOWN", []
    targets_valid = target_state != "UNKNOWN"
    target_count = len(tg)
    no_targets_configured = targets_valid and not tg
    all_targets_down = targets_valid and bool(tg) and not any(item.get("health") == "up" for item in tg)
    if no_targets_configured or all_targets_down:
        target_state = "DEGRADED"
    t_up = sum(1 for t in tg if t.get("health") == "up") if target_state != "UNKNOWN" else None
    t_down = ([{"instance": (t.get("labels") or {}).get("instance"), "url": t.get("scrapeUrl")}
               for t in tg if t.get("health") != "up"] if target_state != "UNKNOWN" else [])

    groups = provider_state(rules, "groups")
    rules_state = "UNKNOWN" if groups is None else "NORMAL"
    rules_valid = rules_state != "UNKNOWN" and all(
        isinstance(g, dict) and isinstance(g.get("rules"), list) and all(
            isinstance(r, dict)
            and (
                (r.get("type") == "alerting" and isinstance(r.get("state"), str) and r.get("state") in {"firing", "pending", "inactive"})
                or (r.get("type") == "recording" and isinstance(r.get("query"), str))
            )
            and isinstance(r.get("name"), (str, type(None)))
            and isinstance(r.get("lastError"), (str, type(None)))
            for r in g["rules"]
        )
        for g in groups
    )
    if not rules_valid:
        rules_state, groups = "UNKNOWN", []
    rl = [{"name": r.get("name"), "state": r.get("state") if r.get("type") == "alerting" else None,
           "query": r.get("query") if r.get("type") == "recording" else None,
           "type": r.get("type"), "error": bool(r.get("lastError"))}
          for g in groups for r in g["rules"]]
    r_firing = [r for r in rl if r["state"] == "firing"]
    r_errors = [r for r in rl if r["error"]]
    r_total = sum(len(g["rules"]) for g in groups) if rules_state != "UNKNOWN" else None
    rule_state = "UNKNOWN" if rules_state == "UNKNOWN" else "DEGRADED" if r_errors else "NORMAL"
    firing_detail_payload = rules if isinstance(rules, dict) and rules.get("status") == "success" and isinstance(rules.get("data"), dict) else None
    firing_detail_groups = firing_detail_payload["data"].get("groups") if firing_detail_payload else None
    firing_detail_state = "KNOWN" if isinstance(firing_detail_groups, list) else "UNKNOWN"
    firing_details = []

    def _firing_detail_invalid():
        nonlocal firing_detail_state
        firing_detail_state = "UNKNOWN"
        firing_details.clear()

    for group in firing_detail_groups or []:
        if not isinstance(group, dict):
            _firing_detail_invalid()
            break
        group_rules = group.get("rules")
        if not isinstance(group_rules, list):
            _firing_detail_invalid()
            break
        for rule in group_rules:
            alerts = rule.get("alerts") if isinstance(rule, dict) else None
            if not isinstance(rule, dict) or not isinstance(alerts, list) or not all(isinstance(a, dict) for a in alerts):
                _firing_detail_invalid()
                break
            if rule.get("state") == "firing":
                firing_details.append({"rule": rule.get("name"), "alerts": alerts})
        if firing_detail_state != "KNOWN":
            break

    # service-probe metrics
    svc_total = svc_up = 0
    svc_down = []
    service_samples = 0
    service_malformed_samples = 0
    service_sample_at = None
    if probe_text is not None:
        for line in probe_text.splitlines():
            if line.startswith("fleet_service_probe_last_success_timestamp_seconds "):
                try:
                    parsed_sample_at = float(line.rsplit(None, 1)[1])
                    if math.isfinite(parsed_sample_at) and parsed_sample_at > 0:
                        service_sample_at = parsed_sample_at
                except (IndexError, ValueError):
                    service_malformed_samples += 1
                continue
            if not line.startswith("fleet_service_up{"):
                continue
            label_match = re.search(r'^[^{}]+\{([^}]*)\}', line)
            value_match = re.search(r"\s+(-?\d+(?:\.\d+)?)\s*$", line)
            if not label_match or not value_match:
                service_malformed_samples += 1
                continue
            labels = {}
            for label in re.finditer(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:[^"\\]|\\.)*)"', label_match.group(1)):
                labels[label.group(1)] = re.sub(r'\\([\\"n])', lambda m: {"n": "\n", '"': '"', "\\": "\\"}[m.group(1)], label.group(2))
            if not labels.get("svc_name") or not labels.get("svc_host") or not labels.get("svc_port"):
                service_malformed_samples += 1
                continue
            service_samples += 1
            svc_total += 1
            name = labels["svc_name"]
            sample_value = float(value_match.group(1))
            if sample_value not in (0.0, 1.0):
                service_malformed_samples += 1
            elif sample_value == 1.0:
                svc_up += 1
            else:
                svc_down.append(name)

    # 守护状态（macOS launchctl / Linux systemd 双平台）
    guards = []
    import time as _t
    import subprocess
    is_mac = _pf.system() == "Darwin"
    # 先取一次 launchctl 全量（macOS），避免每项都调
    _launchd_list = ""
    if is_mac:
        try:
            _launchd_list = subprocess.run(
                ["launchctl", "list"], capture_output=True, text=True, timeout=5
            ).stdout
        except Exception:
            _launchd_list = ""

    guards_ssh_target = _os.environ.get("FLEET_GUARDS_SSH_TARGET", "").strip()
    remote_guards = None
    if guards_ssh_target:
        guards_ssh_key = _os.environ.get("FLEET_GUARDS_SSH_KEY", "").strip() or str(Path.home() / ".ssh" / "id_ed25519")
        remote_guards = _fetch_remote_guards_via_ssh(guards_ssh_target, guards_ssh_key, _t.time())
    for label, ledger, max_age in _GUARD_SPECS:
        if guards_ssh_target:
            rinfo = remote_guards.get(label) if isinstance(remote_guards, dict) else None
            running = rinfo.get("running") if isinstance(rinfo, dict) and isinstance(rinfo.get("running"), bool) else None
            age = rinfo.get("age_s") if isinstance(rinfo, dict) and isinstance(rinfo.get("age_s"), int) else None
            if label == "com.local.fleet-service-probe" and service_sample_at is not None:
                age = int(_t.time() - service_sample_at)
        elif is_mac:
            running = label in _launchd_list
            age = None
            if ledger.endswith(".jsonl"):
                ledger_path = (FLEET_STATE.parent / ledger) if "/" in ledger else (FLEET_STATE / ledger)
                age = _ledger_age_seconds(ledger_path, _t.time())
            elif label == "com.local.fleet-service-probe" and service_sample_at is not None:
                age = int(_t.time() - service_sample_at)
        else:
            # Linux：守护跑在 MBP 上，这里只能看台账新鲜度（running=None 表示无法判定）
            running = None
            age = None
            if ledger.endswith(".jsonl"):
                ledger_path = (FLEET_STATE.parent / ledger) if "/" in ledger else (FLEET_STATE / ledger)
                age = _ledger_age_seconds(ledger_path, _t.time())
            elif label == "com.local.fleet-service-probe" and service_sample_at is not None:
                age = int(_t.time() - service_sample_at)
        guards.append({
            "label": label.replace("com.local.", "").replace("com.genesis.", ""),
            "running": running,
            "age_s": age,
            "stale": (age is not None and age > max_age),
        })

    service_max_age = 120
    service_sample_age = (time.time() - service_sample_at) if service_sample_at is not None else None
    service_stale = service_sample_age is None or service_sample_age < 0 or service_sample_age > service_max_age
    if service_stale:
        service_error = "service-probe last successful observation is stale or missing"
    elif service_malformed_samples:
        service_error = f"service-probe response incomplete ({service_malformed_samples} malformed samples)"
    elif service_samples == 0:
        service_error = "service-probe returned no samples or incomplete coverage"
    elif svc_up == 0:
        service_error = "no service probe is reachable"
    else:
        service_error = None
    rules_valid = rules_state != "UNKNOWN"
    return web.json_response({
        "ts": _t.time(),
        "prometheus": {
            "state": target_state if targets_valid else "UNKNOWN",
            "up": t_up,
            "total": target_count if targets_valid else None,
            "down": t_down if targets_valid else [],
            "error": ("Prometheus targets unavailable" if not targets_valid else
                      "Prometheus target set is empty" if no_targets_configured else
                      "all Prometheus targets are down or unknown" if all_targets_down else None),
        },
        "rules": {"state": rule_state, "total": r_total, "firing": r_firing, "errors": r_errors, "error": None if rules_state != "UNKNOWN" else "Prometheus rules unavailable"},
        "firing_details": {"state": firing_detail_state, "items": firing_details, "error": None if firing_detail_state == "KNOWN" else "firing detail provider unavailable or malformed"},
        "services": {
            "state": "UNKNOWN" if probe_text is None else "DEGRADED" if service_stale or service_malformed_samples or service_samples == 0 or svc_up == 0 else "NORMAL",
            "observed_at": service_sample_at,
            "age_s": round(service_sample_age, 1) if service_sample_age is not None else None,
            "stale_after_s": service_max_age,
            "total": svc_total if probe_text is not None else None,
            "up": svc_up if probe_text is not None else None,
            "down": svc_down,
            "error": ("service-probe metrics unavailable" if probe_text is None else
                      service_error),
        },
        "guards": guards,
    })


async def h_ops_firing(request):
    """当前 firing 告警明细（Prometheus 源）"""
    import asyncio
    loop = asyncio.get_event_loop()
    rules = await loop.run_in_executor(
        None, lambda: _http_json(f"{PROM}/api/v1/rules"))
    firing = []
    for g in (rules or {}).get("data", {}).get("groups", []):
        for r in g.get("rules", []):
            if r.get("state") != "firing":
                continue
            for a in r.get("alerts", []):
                firing.append({
                    "rule": r.get("name"),
                    "labels": a.get("labels", {}),
                    "activeAt": a.get("activeAt"),
                    "value": a.get("value"),
                })
    return web.json_response({"ts": __import__("time").time(), "firing": firing})


async def h_ops_health(request):
    """中枢自身健康（各依赖是否可达）"""
    import asyncio
    loop = asyncio.get_event_loop()
    deps = {
        "prometheus": f"{PROM}/-/healthy",
        "grafana": "http://127.0.0.1:3300/api/health",
        "loki": "http://100.122.55.191:3100/ready",
        "service-probe": f"{PROBE}/health",
    }

    results = await asyncio.gather(*[
        loop.run_in_executor(None, _dep_http_status, u) for u in deps.values()
    ])
    return web.json_response({
        "state": "KNOWN" if all(isinstance(value, int) for value in results) else "UNKNOWN",
        "ts": __import__("time").time(),
        "deps": {k: v for k, v in zip(deps.keys(), results)},
    })


AM_BASE = "http://genesis-alertmanager.starling-lungfish.ts.net:9093"
# 凭据路径：MBP 本机；其他节点从环境变量读（FLEET_AM_USER / FLEET_AM_PASS）
AM_CRED = Path.home() / ".config/genesis"


def _am_auth():
    """读 Alertmanager basic auth 凭据（文件优先，环境变量兜底）"""
    import base64 as _b64
    import os as _os2
    u = pw = None
    try:
        u = (AM_CRED / "prometheus-am.username").read_text().strip()
        pw = (AM_CRED / "prometheus-am.password").read_text().strip()
    except Exception:
        pass
    if not u or not pw:
        u = _os2.environ.get("FLEET_AM_USER")
        pw = _os2.environ.get("FLEET_AM_PASS")
    if not u or not pw:
        return None
    return "Basic " + _b64.b64encode(f"{u}:{pw}".encode()).decode()


def _am_get(path: str, timeout: float = 8.0):
    import urllib.request
    auth = _am_auth()
    if not auth:
        return None
    req = urllib.request.Request(f"{AM_BASE}{path}", headers={"Authorization": auth})
    # launchd 环境可能设了 HTTP_PROXY，会拦截 .ts.net 内网域名 → 显式绕过
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as r:
            data = json.loads(r.read().decode())
            print(f"[AM] {path} -> {len(data) if isinstance(data, list) else 'obj'}", flush=True)
            return data
    except Exception as e:
        print(f"[AM] {path} FAILED: {type(e).__name__}: {str(e)[:100]}", flush=True)
        return None


async def h_ops_alertmanager(request):
    """Alertmanager 状态：活跃告警 + 路由配置 + 投递健康"""
    import asyncio
    loop = asyncio.get_event_loop()
    try:
        alerts, status = await asyncio.gather(
            loop.run_in_executor(None, lambda: _am_get("/api/v2/alerts")),
            loop.run_in_executor(None, lambda: _am_get("/api/v2/status")),
        )
    except Exception as e:
        import traceback
        print(f"[ops-alertmanager] ERROR: {e}", flush=True)
        traceback.print_exc()
        return web.json_response({"error": str(e)}, status=502)

    if alerts is None:
        print("[AM] alerts is None!", flush=True)
        alerts = []
    if status is None:
        print("[AM] status is None!", flush=True)
    # 按状态与级别分组
    by_state, by_sev = {}, {}
    for a in alerts:
        st = (a.get("status") or {}).get("state", "?")
        by_state[st] = by_state.get(st, 0) + 1
        sev = (a.get("labels") or {}).get("severity", "none")
        by_sev[sev] = by_sev.get(sev, 0) + 1

    # 路由摘要
    routes = []
    cfg = ((status or {}).get("config") or {}).get("original", "")
    if cfg:
        import re as _re
        for m in _re.finditer(r'- receiver: (\S+)\s*\n\s*matchers:\s*\n((?:\s*- .*\n)+)', cfg):
            recv = m.group(1)
            mats = [x.strip("- ").strip() for x in m.group(2).strip().splitlines() if x.strip().startswith("-")]
            routes.append({"receiver": recv, "matchers": mats})

    return web.json_response({
        "ts": __import__("time").time(),
        "total": len(alerts),
        "by_state": by_state,
        "by_severity": by_sev,
        "alerts": [
            {
                "name": (a.get("labels") or {}).get("alertname"),
                "instance": (a.get("labels") or {}).get("instance"),
                "severity": (a.get("labels") or {}).get("severity"),
                "state": (a.get("status") or {}).get("state"),
                "startedAt": a.get("startsAt"),
            }
            for a in alerts
        ],
        "routes": routes,
        "version": (status or {}).get("versionInfo", {}).get("version"),
        "cluster": (status or {}).get("cluster", {}).get("status"),
    })


async def h_ops_changes(request):
    """最近变更台账（人工变更 + 守护自动操作）"""
    import time as _t
    ledger = Path.home() / ".local/state/fleet-ops/change-log.jsonl"
    rows = []
    if ledger.exists():
        for line in ledger.read_text(errors="replace").strip().splitlines()[-50:]:
            try:
                rows.append(json.loads(line))
            except Exception:
                pass
    # 倒序（最新在前）
    rows.reverse()
    return web.json_response({
        "ts": _t.time(),
        "total": len(rows),
        "recent": rows[:10],
    })


async def h_ops_backup(request):
    """中枢主备状态：默认本机主端 + obs-01 备端，URL/标签均可用环境覆盖。

    备端机器本机 3000 端口可能是 Grafana 而非主 HawkUI，故不能用写死的 127.0.0.1:3000
    在备端冒充主端探针；在备端部署时通过 FLEET_OPS_PRIMARY_OPS_URL 指定真实主端地址。
    """
    import time as _t
    import asyncio
    loop = asyncio.get_event_loop()

    primary_url = _os.environ.get("FLEET_OPS_PRIMARY_OPS_URL") or "http://127.0.0.1:3000/api/ops-center"
    backup_url = _os.environ.get("FLEET_OPS_BACKUP_OPS_URL") or "http://100.108.26.53:3010/api/ops-center"
    primary_label = _os.environ.get("FLEET_OPS_PRIMARY_LABEL") or "中枢 HawkUI"
    backup_label = _os.environ.get("FLEET_OPS_BACKUP_LABEL") or "obs-01 观测中枢"

    def check(url):
        import urllib.request
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(url, timeout=12) as r:
                return r.status
        except Exception:
            return None

    pri_code, bak_code = await asyncio.gather(
        loop.run_in_executor(None, check, primary_url),
        loop.run_in_executor(None, check, backup_url),
    )

    return web.json_response({
        "ts": _t.time(),
        "primary": {"label": primary_label, "status": "正常" if pri_code == 200 else "异常", "ok": pri_code == 200},
        "backup": {"label": backup_label, "status": "正常" if bak_code == 200 else "异常", "ok": bak_code == 200},
        "note": "中枢负责舰队全景与运维总览，obs-01 负责观测栈自监控。主备互为冷备（按各自 /api/ops-center HTTP 200 判可达）。",
    })


async def h_history(request):
    host = request.query.get("host", "")
    hours = min(float(request.query.get("hours", 12)), 48)
    series = {"ts": [], "cpu_used_pct": [], "mem_used_pct": [],
              "load_per_core": [], "net_rx_kbps": [], "net_tx_kbps": []}
    for rec in read_history(hours=hours):
        m = rec.get(host)
        if not isinstance(m, dict):
            continue
        series["ts"].append(rec.get("ts", 0))
        for k in ("cpu_used_pct", "mem_used_pct", "load_per_core", "net_rx_kbps", "net_tx_kbps"):
            series[k].append(m.get(k))
    return web.json_response({"host": host, "hours": hours, **series})


async def h_fleet_trend(request):
    """全舰队历史聚合（只读）。"""
    try:
        hours = float(request.query.get("hours", 24))
    except (TypeError, ValueError):
        hours = 24.0
    hours = min(max(hours, 1.0), 48.0)
    return web.json_response(fleet_trend_cached(hours))


async def h_topology(request):
    return web.json_response(await build_topology())


async def h_network(request):
    """网络设施层(只读): 采集中枢现场的网段/网关/邻居 + 与清单的交叉核对。

    只读缓存, 不在请求里现采: 采集一次 20~25s, 放在请求里会让页签等半天
    (2026-12-04 实测)。刷新由后台预热循环负责, observed_at 说明数据多新。
    缓存空(刚重启)只表示"后台还在采第一份", 请求立刻返回, 不等。
    """
    layer = cached_layer(HUB_ALIAS)
    if not layer.get("observed_at"):
        ensure_network_layer()
    return web.json_response(layer,
                              headers={"Cache-Control": "no-store"})


async def h_domains(request):
    """观察域投影(只读): 算力/存储/网络三域, 对象 = 指标 × 阈值判定 × 证据 × 新鲜度。

    阈值真源仍是 config/thresholds.toml(经 hawkui.thresholds.flatten),
    对象来自清单与现场发现层 —— 本端点只做投影, 不判新阈值、不写任何状态。
    """
    snapshot = build_snapshot()
    hosts = snapshot.get("hosts") or {}
    manifest = dom.load_manifest(INVENTORY_PATH)
    now = time.time()
    try:
        layer = cached_layer(HUB_ALIAS)
        if not layer.get("observed_at"):
            # 刚重启, 后台还没跑出第一份 ⇒ 立刻返回"尚未采集"(诚实),
            # 同时确保有采集在跑, 但绝不在请求里等它。
            ensure_network_layer()
    except Exception:               # 现场层不可用 ⇒ 网络域降级为空, 不影响算力/存储域
        layer = {}
    payload = dom.build_domains(
        hosts=hosts, inventory=INVENTORY, volumes=manifest.get("volumes"),
        facilities=manifest.get("facilities"), rules=read_threshold_rules(),
        network_layer=layer, now=now, direct=direct_mod.last_result(),
        history=history_index(read_history(hours=48)),
        thresholds_raw=read_thresholds_raw(),
    )
    # 观察域对象各自按 observed_at 判新鲜度, 但底层主机快照可能整体读取失败或已过期;
    # 那时三域里的「正常」只是历史投影, 不能当当前结论。把主快照的新鲜度元数据
    # 随投影一并下发, 前端据此降级。
    # 观察域对象各自按 observed_at 判新鲜度, 但底层主机快照可能整体读取失败或已过期;
    # 那时三域里的「正常」只是历史投影, 不能当当前结论。把主快照的新鲜度元数据
    # 随投影一并下发, 前端据此降级。
    payload["source"] = {
        "ts": snapshot.get("ts"),
        "age_s": snapshot.get("age_s"),
        "stale": bool(snapshot.get("stale")),
        "stale_after_s": snapshot.get("stale_after_s"),
        "data_state": snapshot.get("data_state", "UNKNOWN"),
        "state_error": snapshot.get("state_error"),
    }
    return web.json_response(payload, headers={"Cache-Control": "no-store"})


async def h_service_health(request):
    hosts = request.headers.getall("Host", ())
    if len(hosts) != 1 or not re.fullmatch(r"(?:localhost|127\.0\.0\.1)(?::[0-9]{1,5})?", hosts[0], re.IGNORECASE):
        raise web.HTTPForbidden()
    reading = await fetch_service_health(CONFIG["service_health"])
    return web.json_response(reading, headers={"Cache-Control": "no-store"})


async def h_alerts_config_get(request):
    """阈值真源视图: 组(可编辑的数值档) + 面板可评估规则 + 真源路径。"""
    try:
        raw = thr.parse(FLEET_THRESHOLDS_PATH.read_text())
    except OSError:
        raw = {}
    return web.json_response({
        "groups": thr.groups_view(raw),
        "thresholds": CONFIG["thresholds"],
        "source": "config/thresholds.toml",
        "source_note": "hub 上采集器正在用的那份; 面板只读镜像, 保存会写回 hub",
        "exec_enabled": CONFIG["exec"]["enabled"],
    })


async def h_alerts_config_put(request):
    """保存阈值 —— 写回 hub 的 config/thresholds.toml(唯一事实源)。

    旧实现写面板本机 config.json, 而那份配置谁也不读 ⇒ 改了不起作用。
    现在落到真正生效的那份文件上: base64 传输 + 原子替换, 采集器下一轮(约 5 分钟)生效。
    授权与 exec/notify 同源(总开关 + token)。
    """
    body = await request.json()
    token = (request.headers.get("X-Hawk-Token") or body.get("token") or "")
    if not CONFIG["exec"]["enabled"]:
        return web.json_response({"error": "管理操作未启用(exec.enabled=false)"}, status=403)
    if not secrets.compare_digest(token, CONFIG["exec"]["token"]):
        return web.json_response({"error": "token 无效"}, status=403)
    try:
        groups = thr.validate_groups(body.get("groups"))
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    try:
        current = FLEET_THRESHOLDS_PATH.read_text()
    except OSError:
        return web.json_response({"error": "读不到 config/thresholds.toml"}, status=500)
    updated = thr.apply_groups(current, groups)
    ok, detail = await write_thresholds_hub(updated)
    if not ok:
        return web.json_response({"error": detail}, status=502)
    CONFIG["thresholds"] = read_threshold_rules()
    await broadcast(build_snapshot())
    return web.json_response({"ok": True, "groups": thr.groups_view(thr.parse(updated)),
                              "thresholds": CONFIG["thresholds"],
                              "note": "已写入 hub 的 config/thresholds.toml, 采集器下一轮(约 5 分钟)生效"})


async def write_thresholds_hub(content: str) -> tuple[bool, str]:
    """把 thresholds.toml 写到 hub(原子替换)。返回 (ok, 明细)。

    远端只用 sh + base64(内容含中文注释与引号, base64 传输无歧义) ⇒ 不经 shell 解释。
    """
    payload = base64.b64encode(content.encode("utf-8")).decode("ascii")
    script = (
        "set -e\n"
        "f=\"$HOME/Project/fleet-ops/config/thresholds.toml\"\n"
        "printf '%s' '" + payload + "' | (base64 -D 2>/dev/null || base64 -d 2>/dev/null) > \"$f.new\"\n"
        "mv \"$f.new\" \"$f\"\n"
        "cat \"$f\""
    )
    remote = "sh -c " + shlex.quote(script)
    argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "--", HUB_ALIAS, remote]
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=25)
    except asyncio.TimeoutError:
        return False, "hub 响应超时(25s)"
    except OSError as e:
        return False, f"ssh 启动失败: {e}"
    if proc.returncode != 0:
        return False, f"hub 写入失败: {out.decode(errors='replace')[-300:]}"
    return True, "ok"


async def h_notify(request):
    """告警操作(resolve/silence): 转发到 hub 的 tools/notify.py(alerts.json 真源在 hub)。
    授权与 exec 同源(token + 总开关);action 枚举 + host/check 标识符白名单,
    subprocess 列表传参 + shlex.quote 拼远端命令 —— 无注入面。"""
    body = await request.json()
    token = (request.headers.get("X-Hawk-Token") or body.get("token") or "")
    if not CONFIG["exec"]["enabled"]:
        return web.json_response({"error": "管理操作未启用(exec.enabled=false)"}, status=403)
    if not secrets.compare_digest(token, CONFIG["exec"]["token"]):
        return web.json_response({"error": "token 无效"}, status=403)
    action = body.get("action")
    if action not in ("resolve", "silence"):
        return web.json_response({"error": "action 仅支持 resolve|silence"}, status=400)
    host, check = body.get("host", ""), body.get("check", "")
    if not all(re.fullmatch(r"[A-Za-z0-9._:-]+", s) for s in (host, check)) or not host or not check:
        return web.json_response({"error": "host/check 须为标识符字符集"}, status=400)
    if action == "resolve":
        args = ["--host", shlex.quote(host), "--check", shlex.quote(check)]
    else:  # silence: 位置参数 key(host/check) + --for 时长
        try:
            minutes = max(5, min(24 * 60, int(body.get("for_minutes", 60))))
        except (TypeError, ValueError):
            return web.json_response({"error": "for_minutes 须为分钟数"}, status=400)
        args = [shlex.quote(f"{host}/{check}"), "--for", f"{minutes}m"]
    remote = " ".join(["cd ~/Project/fleet-ops &&", "uv", "run", "--script", "tools/notify.py",
                       action, *args])
    argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "--", HUB_ALIAS, remote]
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=20)
        ok = proc.returncode == 0
        return web.json_response({"ok": ok, "action": action, "host": host, "check": check,
                                  "output": out.decode(errors="replace")[-2000:]},
                                 status=200 if ok else 500)
    except asyncio.TimeoutError:
        return web.json_response({"error": "hub 响应超时(20s)"}, status=504)
    except OSError as e:
        return web.json_response({"error": f"ssh 启动失败: {e}"}, status=500)


async def h_exec_preview(request):
    """前端预检:命令是否在白名单。不执行。"""
    body = await request.json()
    return web.json_response(check_exec(body.get("command", "")))


def check_exec(command: str) -> dict:
    pats = CONFIG["exec"]["allow_patterns"]
    ok = any(fnmatch.fnmatch(command, p) for p in pats)
    return {"allowed": ok, "patterns": pats, "enabled": CONFIG["exec"]["enabled"]}


async def h_exec(request):
    """远程命令执行。三层授权:总开关 + token + 命令白名单;主机必须来自 fleet 名单。"""
    body = await request.json()
    host, command = body.get("host", ""), body.get("command", "").strip()
    token = (request.headers.get("X-Hawk-Token") or body.get("token") or "")

    if not CONFIG["exec"]["enabled"]:
        return web.json_response({"error": "远程执行未启用(config.json exec.enabled=false)"}, status=403)
    if not secrets.compare_digest(token, CONFIG["exec"]["token"]):
        return web.json_response({"error": "token 无效"}, status=403)
    if not command or ";" in command or "&&" in command or "|" in command or "`" in command or "$(" in command:
        return web.json_response({"error": "命令含非法字符(禁止链式/管道/替换)"}, status=400)
    if not check_exec(command)["allowed"]:
        return web.json_response({"error": "命令不在白名单内"}, status=403)

    host_info = read_state().get("hosts", {}).get(host)
    alias = resolve_ssh_alias(host)
    if host_info is None or not alias:
        return web.json_response({"error": f"未知主机或无 ssh 别名: {host}"}, status=400)

    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", alias, command]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=CONFIG["exec"]["timeout_s"])
        result = {"host": host, "command": command, "exit": proc.returncode,
                  "output": out.decode(errors="replace")[-8000:], "ts": time.time()}
    except asyncio.TimeoutError:
        result = {"host": host, "command": command, "exit": -1,
                  "output": f"[超时 >{CONFIG['exec']['timeout_s']}s]", "ts": time.time()}
    except OSError as e:
        result = {"host": host, "command": command, "exit": -1,
                  "output": f"[启动失败: {e}]", "ts": time.time()}
    return web.json_response(result)


async def h_ws(request):
    ws = web.WebSocketResponse(heartbeat=30)
    await ws.prepare(request)
    ws_clients.add(ws)
    await ws.send_str(json.dumps(build_snapshot(), ensure_ascii=False))
    try:
        async for msg in ws:
            if msg.type == WSMsgType.TEXT and msg.data == "ping":
                await ws.send_str("pong")
    finally:
        ws_clients.discard(ws)
    return ws


async def h_index(request):
    return web.FileResponse(WEB_DIR / "index.html")


# ───────────────────────── 启动 ─────────────────────────


@web.middleware
async def _static_no_cache(request, handler):
    """静态资源 no-cache(2026-12-10): 浏览器对无缓存头资源做启发式缓存,
    改版后用户侧持续吃到旧 app.js/style.css —— revalidate 每次发生, 改动秒生效。"""
    resp = await handler(request)
    path = request.path
    if path == "/" or path.startswith(("/app.js", "/style.css", "/vendor")):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


def make_app(*, config_path: Path | None = None, state_path: Path | None = None,
             product_probe_reader=None, product_request_boundary=None,
             enable_live_http=True) -> web.Application:
    global CONFIG, CONFIG_PATH, FLEET_STATE
    if config_path is not None:
        CONFIG_PATH = Path(config_path)
    if state_path is not None:
        FLEET_STATE = Path(state_path)
    CONFIG = load_config()
    _cache.update(state_mtime=0.0, state=None, state_error=None)
    _topo_cache.update(at=0.0, data=None)
    app = web.Application(middlewares=[_static_no_cache])
    app[PRODUCT_ENTRIES_ENABLED_KEY] = enable_live_http
    app[_PRODUCT_REQUEST_BOUNDARY_KEY] = product_request_boundary or _catalog_request_blocked
    app[product_probe_reader_key] = product_probe_reader or _http_status
    app[_EFFECTIVE_HAWKUI_PORT_KEY] = int(_os.environ.get("HAWKUI_PORT", CONFIG["port"]))
    app.router.add_get("/", h_index)
    app.router.add_get("/api/overview", h_overview)
    app.router.add_get("/api/product/entries", h_product_entries, allow_head=False)
    app.router.add_get("/api/ops-center", h_ops_center)
    app.router.add_get("/api/ops-firing", h_ops_firing)
    app.router.add_get("/api/ops-health", h_ops_health)
    app.router.add_get("/api/ops-alertmanager", h_ops_alertmanager)
    app.router.add_get("/api/ops-changes", h_ops_changes)
    app.router.add_get("/api/ops-backup", h_ops_backup)
    app.router.add_get("/api/history", h_history)
    app.router.add_get("/api/fleet/trend", h_fleet_trend)
    app.router.add_get("/api/topology", h_topology)
    app.router.add_get("/api/network", h_network)
    app.router.add_get("/api/domains", h_domains)
    app.router.add_get("/api/service-health", h_service_health, allow_head=False)
    app.router.add_get("/api/alerts-config", h_alerts_config_get)
    app.router.add_put("/api/alerts-config", h_alerts_config_put)
    app.router.add_post("/api/exec/preview", h_exec_preview)
    app.router.add_post("/api/exec", h_exec)
    app.router.add_post("/api/notify", h_notify)
    app.router.add_get("/ws", h_ws)
    app.router.add_static("/", WEB_DIR)
    return app


async def main():
    app = make_app()
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    # 2026-12-14：绑定地址/端口可用环境变量覆盖（默认行为不变）。
    # 为什么需要：备用机要把 hawkui 跑在 3001（3000 被 Grafana 占用），
    # 且要绑 tailnet IP 才能被网关 upstream 直连（否则主备做不了）。
    # 用环境变量而非 CLI 参数：不改动既有调用方式（watchdog 仍是裸 exec）。
    import os as _os
    _host = _os.environ.get("HAWKUI_HOST", "127.0.0.1")
    _port = int(_os.environ.get("HAWKUI_PORT", CONFIG["port"]))
    site = web.TCPSite(runner, _host, _port)
    await site.start()
    print(f" HawkUI-Fleet  http://{_host}:{_port}"
          f"  (exec={'on' if CONFIG['exec']['enabled'] else 'OFF'})", flush=True)
    asyncio.create_task(observation_warm_loop())
    await watcher_loop()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
