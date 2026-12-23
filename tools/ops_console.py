#!/usr/bin/env python3
"""运维中枢 · 体系实时观察台（只读聚合层）。

定位：把分散在各权威里的运行事实聚到**一个**页面看全貌。
  - 设备：fleet-ops state.json（权威在 fleet-ops 采集器）
  - SLO：slo-history.jsonl + config/ops-hub-slo.toml
  - 作业：jobs.jsonl
  - 告警：alerts.json
  - 调度：crontab
  - 网络：tailscale status
  本服务**不持有任何权威**，不写任何状态（除自身日志），是纯读面。

与其他面板的关系（不重复、不竞争）：
  - HawkUI :3000     设备级明细（本页只取汇总）
  - 世界观察台 :18633 战略级六视图（本页取其运行态摘要）
  - 本页 :18634      运行态总览，10 秒刷新，专看"现在有没有事"

用法：
    python3 tools/ops_console.py --port 18634
    python3 tools/ops_console.py --port 18634 --offline   # 不做上游 HTTP 探测（测试用）
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

try:
    from tailscale_runtime import tailscale_command
except ModuleNotFoundError:  # 作为 tools/ops_console.py 直接执行时
    from tools.tailscale_runtime import tailscale_command

REPO = Path(__file__).resolve().parent.parent
STATE = Path.home() / ".local/state/fleet-ops"

# ── 访问计数（L4「真实用户使用」的量化证据）──────────────────────────────
# 设计约束：
#   · 不记 IP / UA / 路径参数 —— 只记「哪天、哪类入口、多少次」，无隐私风险。
#   · 内存累加，按周期落盘：前端每 5s 轮询 /api/observe，逐次写盘会造成无谓 IO。
#   · 只保留最近 30 天，文件不会无限增长。
ACCESS_STATE = STATE / "access-counts.json"
_ACCESS_MEM: dict[str, dict[str, int]] = {}   # {"YYYY-MM-DD": {"/": n, "/api/observe": m}}
_ACCESS_LAST_FLUSH = [0.0]
_ACCESS_LOCK = __import__("threading").Lock()
_ACCESS_KEEP_DAYS = 30


def _access_bucket(path: str) -> str | None:
    """把请求归成粗粒度桶；返回 None 表示**不计数**。

    刻意只保留两类：页面（/）与数据接口（/api/observe）。
    /healthz 是自检、favicon 是浏览器噪声——都不代表"有人在使用"，
    计入会虚增 L4「真实用户使用」的证据。
    """
    if path == "/api/observe":
        return "/api/observe"
    if path in ("/", "/index.html"):
        return "/"
    return None


def _access_bump(path: str) -> None:
    key = _access_bucket(path)
    if key is None:
        return
    today = time.strftime("%Y-%m-%d")
    with _ACCESS_LOCK:
        day = _ACCESS_MEM.setdefault(today, {})
        day[key] = day.get(key, 0) + 1


def _access_flush(force: bool = False) -> None:
    """把内存计数并入磁盘；默认 60s 内只写一次。"""
    now = time.time()
    if not force and now - _ACCESS_LAST_FLUSH[0] < 60:
        return
    with _ACCESS_LOCK:
        if not _ACCESS_MEM:
            return
        try:
            disk = json.loads(ACCESS_STATE.read_text(encoding="utf-8")) if ACCESS_STATE.exists() else {}
        except Exception:
            disk = {}
        for day, buckets in _ACCESS_MEM.items():
            target = disk.setdefault(day, {})
            for k, v in buckets.items():
                target[k] = target.get(k, 0) + v
        _ACCESS_MEM.clear()
        # 只留最近 N 天
        keep = sorted(disk.keys())[-_ACCESS_KEEP_DAYS:]
        disk = {d: disk[d] for d in keep}
        try:
            ACCESS_STATE.parent.mkdir(parents=True, exist_ok=True)
            ACCESS_STATE.write_text(json.dumps(disk, ensure_ascii=False, sort_keys=True, indent=1),
                                    encoding="utf-8")
            _ACCESS_LAST_FLUSH[0] = now
        except Exception:
            pass


def _access_summary() -> dict:
    """返回近 7 天 / 今日的访问汇总（含尚未落盘的内存部分）。"""
    _access_flush()
    try:
        disk = json.loads(ACCESS_STATE.read_text(encoding="utf-8")) if ACCESS_STATE.exists() else {}
    except Exception:
        disk = {}
    with _ACCESS_LOCK:
        merged = {d: dict(b) for d, b in disk.items()}
        for d, b in _ACCESS_MEM.items():
            tgt = merged.setdefault(d, {})
            for k, v in b.items():
                tgt[k] = tgt.get(k, 0) + v
    days = sorted(merged.keys())[-7:]
    week_total = sum(sum(merged[d].values()) for d in days)
    today = time.strftime("%Y-%m-%d")
    return {
        "today": merged.get(today, {}),
        "today_total": sum(merged.get(today, {}).values()),
        "last7_days": {d: sum(merged[d].values()) for d in days},
        "last7_total": week_total,
        "days_recorded": len(merged),
        "note": "只记天数/入口/次数，不记 IP/UA",
    }

import ssl as _ssl

# 内网服务多为自签证书；探测只关心"服务是否在应答"，不校验公信链。
# 这是**探测专用**的宽松上下文，不影响任何对外 TLS 校验。
_UNVERIFIED = _ssl._create_unverified_context()


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """探测期**不跟随** 3xx 重定向。

    ⚠ 2026-12-23 实测（derp-tencent-sh）：/derp/probe 回 **302** →
      https://100.84.129.26/derp/probe（改指 443，而 derper 的 TLS 在 8443）
      ⇒ urllib 默认跟随 ⇒ TLS record layer failure ⇒ **服务明明在应答却被记成「真 DOWN」**。
    ⇒ 探针只问「有没有应答」，不替服务做跳转决策；3xx 按仓内既有口径（anycast/vip_health：
      「401/403/404/302 都说明服务在应答 ⇒ alive」）算**有应答**。
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_NO_PROXY = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    urllib.request.HTTPSHandler(context=_UNVERIFIED),
    _NoRedirectHandler(),
)

# 上游服务：本机回环探测（不经代理，避免 Clash 对 *.ts.net 的 502 假阳性）
UPSTREAM = {
    "hawkui": "http://127.0.0.1:3000/api/overview",
    "observatory": "http://127.0.0.1:18633/world.html",
}

_CACHE: dict[str, Any] = {"at": 0.0, "data": None}


def _toml_loads(text: str):
    """解析 TOML，兼容 3.9/3.11+。

    为什么需要：备用机(unit-mac-04)要用**系统 /usr/bin/python3（3.9.6）**跑本服务，
    因为它是唯一已在 macOS 应用防火墙入站白名单里的解释器（实测
    `socketfilterfw --listapps` 第 11 项 = /usr/bin/python3 Allow incoming）。
    homebrew 的 3.15 不在白名单 ⇒ 绑 tailnet IP 时入站被挡 ⇒ 网关探不到。
    3.9 没有标准库 tomllib ⇒ 回退 tomli（pip 可装）。
    """
    try:
        import tomllib  # type: ignore
        return tomllib.loads(text)
    except ModuleNotFoundError:
        import tomli  # type: ignore
        return tomli.loads(text)


def _toml_load_bytes(raw: bytes):
    return _toml_loads(raw.decode("utf-8"))


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _read_jsonl_tail(path: Path, n: int = 500) -> list[dict]:
    if not path.exists():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-n:]
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def _probe(url: str, timeout: float = 4.0) -> dict:
    t0 = time.time()
    try:
        with _NO_PROXY.open(url, timeout=timeout) as resp:
            resp.read(2048)
            return {"up": True, "http": resp.status, "latency_ms": round((time.time() - t0) * 1000, 1)}
    except urllib.error.HTTPError as exc:
        return {"up": exc.code == 200, "http": exc.code, "latency_ms": round((time.time() - t0) * 1000, 1)}
    except Exception as exc:
        return {"up": False, "http": 0, "latency_ms": round((time.time() - t0) * 1000, 1), "error": type(exc).__name__}


def _tailscale() -> dict:
    """读 tailscale 状态，使用统一的真实 CLI/socket 解析。"""
    try:
        cmd = tailscale_command("status", "--json")
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    except Exception as exc:
        return {"ok": False, "error": f"tailscale CLI/daemon 不可达: {type(exc).__name__}"}
    if p.returncode != 0:
        detail = (p.stderr or "").strip()
        return {
            "ok": False,
            "error": f"tailscale CLI/daemon 不可达{(': ' + detail) if detail else ''}",
        }
    try:
        d = json.loads(p.stdout or "{}")
    except json.JSONDecodeError as exc:
        return {"ok": False, "error": f"tailscale status JSON 无效: {exc.msg}"}
    peers = d.get("Peer") or {}
    online = sum(1 for x in peers.values() if x.get("Online"))
    self_info = d.get("Self") or {}
    return {
        "ok": True,
        "self": self_info.get("HostName"),
        "self_online": bool(self_info.get("Online")),
        "peers": len(peers),
        "peers_online": online,
        "tags": self_info.get("Tags") or [],
    }


def _cron() -> dict:
    try:
        p = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=8)
        lines = [l for l in (p.stdout or "").splitlines() if l.strip() and not l.strip().startswith("#")]
        jobs = [l for l in lines if not l.strip().startswith("PATH=")]
        return {"ok": p.returncode == 0, "entries": len(jobs)}
    except Exception:
        return {"ok": False, "entries": 0}


def _slo() -> dict:
    cfg = None
    try:
        cfg = _toml_load_bytes((REPO / "config/ops-hub-slo.toml").read_bytes())
    except Exception:
        cfg = None
    hist = _read_jsonl_tail(STATE / "slo-history.jsonl", 12)
    last = hist[-1] if hist else None
    # 从最近记录推导违约项：任一项 up=False 或 rate<目标
    violations = []
    if last:
        for name, probe in (last.get("probes") or {}).items():
            if not probe.get("up"):
                violations.append(f"{name} 不可用")
        for job, st in (last.get("jobs") or {}).items():
            rate = st.get("rate")
            if rate is not None and rate < 0.995:
                violations.append(f"{job} 成功率 {rate:.2%}")
    return {
        "configured": cfg is not None,
        "samples": len(hist),
        "last_sample_age_s": None if not last else round(time.time() - last.get("ts", 0), 1),
        "violations": violations,
        "nature": (cfg or {}).get("meta", {}).get("assessment_nature", "UNKNOWN") if cfg else "UNKNOWN",
    }


def _jobs() -> dict:
    rows = _read_jsonl_tail(STATE / "jobs.jsonl", 800)
    cutoff = time.time() - 3600
    recent = [r for r in rows if (r.get("ts") or 0) >= cutoff]
    agg: dict[str, dict] = {}
    for r in recent:
        j = r.get("job") or "?"
        a = agg.setdefault(j, {"ok": 0, "fail": 0, "last_ts": 0})
        if r.get("status") == "ok":
            a["ok"] += 1
        else:
            a["fail"] += 1
        a["last_ts"] = max(a["last_ts"], r.get("ts") or 0)
    out = {}
    for j, a in agg.items():
        tot = a["ok"] + a["fail"]
        out[j] = {
            "ok": a["ok"],
            "fail": a["fail"],
            "rate": round(a["ok"] / tot, 4) if tot else None,
            "age_s": round(time.time() - a["last_ts"], 0) if a["last_ts"] else None,
        }
    return out


def _alerts() -> dict:
    d = _read_json(STATE / "alerts.json") or {}
    if not isinstance(d, dict):
        return {"total": 0}
    total = len(d)
    sev: dict[str, int] = {}
    failed = 0
    now = time.time()
    recent_1h = 0
    for v in d.values():
        if not isinstance(v, dict):
            continue
        s = v.get("delivery_severity") or v.get("severity") or "?"
        sev[s] = sev.get(s, 0) + 1
        if v.get("delivery_status") and v.get("delivery_status") != "delivered":
            failed += 1
        if (v.get("last_attempt_ts") or 0) > now - 3600:
            recent_1h += 1
    return {"total": total, "by_severity": sev, "delivery_failed": failed, "recent_1h": recent_1h}


SERVICE_REGISTRY = REPO / "config/tailscale-service-registry.toml"


def _this_host() -> str:
    """本机在清单里的 host id（用于判定"服务是否就在本机"）。"""
    try:
        return subprocess.run(["hostname", "-s"], capture_output=True, text=True, timeout=5).stdout.strip()
    except Exception:
        return ""


def _service_inventory() -> dict:
    """读取「服务发现 × 注册表」对账结果（由 cron 定期产出）。

    为什么不在这里现扫：全 fleet 发现要逐台 SSH，单次可达分钟级，
    会拖垮面板。所以拆成两段——cron 产出 service-inventory.json，面板只读。
    """
    p = STATE / "service-inventory.json"
    if not p.exists():
        return {"available": False,
                "note": "尚未生成；运行 tools/service_inventory.py --write"}
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"available": False, "note": f"读取失败: {exc}"}
    rows = d.get("rows") or []
    unreg = [r for r in rows if r.get("status") == "UNREGISTERED"]
    missing = [r for r in rows if r.get("status") == "MISSING" and not r.get("by_design")]
    by_design = [r for r in rows if r.get("status") == "MISSING" and r.get("by_design")]
    unreach = [r for r in rows if r.get("status") == "UNREACHABLE"]
    return {
        "available": True,
        "generated_at": d.get("generated_at"),
        "nodes_scanned": d.get("nodes_scanned"),
        "nodes_total": d.get("nodes_total"),
        "ok": sum(1 for r in rows if r.get("status") == "OK"),
        "unregistered": len(unreg),
        "missing": len(missing),
        "by_design": len(by_design),
        "unreachable": len(unreach),
        "top_unregistered": [
            {"node": r.get("node"), "port": r.get("port"), "name": r.get("name"),
             "exposed_via": r.get("exposed_via")}
            for r in unreg[:12]
        ],
        "top_missing": [
            {"node": r.get("node"), "port": r.get("port"), "name": r.get("name")}
            for r in missing[:12]
        ],
        "unreachable_nodes": [r.get("node") for r in unreach],
    }


def _maintenance_set() -> set[str]:
    """处于维护窗口的服务名集合（由 tools/service_ctl.py maintenance on 写入）。"""
    p = STATE / "maintenance.json"
    if not p.exists():
        return set()
    try:
        return set((json.loads(p.read_text(encoding="utf-8")) or {}).keys())
    except Exception:
        return set()


def _task_inventory() -> dict:
    """读取任务对账结果（cron/LaunchAgent × jobs.jsonl），由 cron 定期产出。"""
    p = STATE / "task-inventory.json"
    if not p.exists():
        return {"available": False, "note": "尚未生成；运行 tools/task_inventory.py --write"}
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"available": False, "note": f"读取失败: {exc}"}
    return {
        "available": True,
        "generated_at": d.get("generated_at"),
        "jobs_total": d.get("jobs_total"),
        "counts": d.get("counts") or {},
        "stalled": d.get("stalled") or [],
        "failing": d.get("failing") or [],
        "degraded": d.get("degraded") or [],
        "undeclared": d.get("undeclared") or [],
    }


# ⚠ 超时从 4.0s 降到 1.5s（2026-12-16 实测）：
#   55 个服务 × 上限 24 并发 ⇒ 最坏要 3 批 ⇒ 3×4s = 12s，
#   实测 /api/observe 耗时 4.2s，**超过调用方 4s 超时** ⇒ 观测面假死。
#   本机服务毫秒级即返回；跨机不可达的目标 1.5s 足够判定（再长也不会有结果）。
PROBE_TIMEOUT_S = 1.5
PROBE_WORKERS = 48

# ── 探针地址口径（2026-12-23 第六轮自检「观测受限 35/60」根因修复）────────────────
# ⚠ 本段修的是**观测方法**，不是服务：注册表头部已写明「验活一律走 VIP+health_path」，
#   但本函数此前按另外三套口径拼地址 ⇒ ⇒ 观测面自曝 35/60 受限（实为假盲）。
#   四处口径错配（均 2026-12-23 在 unit-ops-01 实测钉死，非推断）：
#   ① 本机 serve 服务探 127.0.0.1:<vip_port>（vip_port=80 是**对外**端口）⇒ Connection refused。
#      实测：127.0.0.1:3000=200 / :80=refused。
#   ② 远端 serve 服务用注册表 host 字段拼 MagicDNS 名 —— 该字段是 **access_name**，
#      不是 tailnet 名（genesis-obs-01 的 access_name=unit-ops-02、tailnet_name=genesis-obs-01）
#      ⇒ unit-ops-02.* 解析失败（NXDOMAIN）。
#   ③ MagicDNS 名字在 Linux（中枢）上 **v6 优先解析** ⇒ 1.5s 探测预算被 v6 尝试吃光
#      ⇒ 名字口径即使拼对也会假盲（实测中枢同名探 3012ms，v4 直连仅 3ms）。
#      ⇒ 改为**按 VIP 的 100.x IPv4 字面量探测**（同 tools/anycast_http_probe.py 口径），
#         顺带绕开单位网节点 MagicDNS 缺失（config/vip_ip_map.json 静态映射兜底）。
#   ④ 本机 native 服务只绑一种地址：ops-origin 只绑回环、fleet-ntfy 只绑 tailnet IP
#      ⇒ 单一口径必误判 ⇒ 本机 native 按「回环优先、tailnet IP 兜底」双候选。
TAILNET_DOMAIN = "starling-lungfish.ts.net"
HOSTS_INVENTORY = REPO / "inventory" / "hosts.toml"

# inventory/hosts.toml 解析缓存（60s）：清单不会秒级变，没必要每次 /api/observe 重读
_HOSTS_CACHE: dict[str, Any] = {"at": 0.0, "data": None}


def _hosts_inventory() -> list[dict]:
    """inventory/hosts.toml 里的 [[host]] 条目（带 60s 缓存）。"""
    now = time.time()
    if _HOSTS_CACHE["data"] is not None and now - _HOSTS_CACHE["at"] < 60:
        return _HOSTS_CACHE["data"]
    rows: list[dict] = []
    try:
        raw = _toml_loads(HOSTS_INVENTORY.read_text(encoding="utf-8"))
        for h in raw.get("host", []) or []:
            if isinstance(h, dict):
                rows.append(h)
    except Exception:
        rows = []
    _HOSTS_CACHE["data"] = rows
    _HOSTS_CACHE["at"] = now
    return rows


def _host_identity_index() -> dict[str, dict]:
    """{id / access_name / tailnet_name / tailnet_ip → host 条目}。"""
    idx: dict[str, dict] = {}
    for h in _hosts_inventory():
        for k in ("id", "access_name", "tailnet_name", "tailnet_ip"):
            v = h.get(k)
            if v:
                idx.setdefault(str(v), h)
    return idx


def _local_host_aliases() -> set[str]:
    """本机身份别名集合。

    ⚠ 注册表 host 字段是 **access_name**，而 hostname -s 给的是 tailnet 名
      ⇒ 直接相等比较会漏判「服务就在本机」（实测 genesis-obs-01：access_name=unit-ops-02、
      tailnet_name=genesis-obs-01）。⇒ 用 inventory/hosts.toml 把本机的
      id/access_name/tailnet_name 一次性收齐。
    """
    hostname = _this_host()
    if not hostname:
        return set()
    aliases = {hostname}
    for h in _hosts_inventory():
        names = {str(h.get(k)) for k in ("id", "access_name", "tailnet_name") if h.get(k)}
        if hostname in names:
            aliases |= names
    return aliases


def _node_tailnet_name(host_field: str, address: str) -> str:
    """注册表 host 字段（access_name）→ 真实 tailnet 名（inventory/hosts.toml 为准）。"""
    idx = _host_identity_index()
    ent = idx.get(str(host_field)) or idx.get(str(address)) or {}
    return str(ent.get("tailnet_name") or host_field or "")


def _vip_ip(name: str) -> str:
    """VIP 名 → 100.x IPv4（DNS 优先，静态映射回退）。

    ⚠ 口径真源是 tools/anycast_http_probe.py 的 resolve_vip_ip（同一份解析，不另起炉灶）；
      它内部只认 100.x 前缀 ⇒ 天然绕开 AAAA 优先问题。
    """
    if not name:
        return ""
    try:
        from anycast_http_probe import resolve_vip_ip as _resolve  # noqa: PLC0415
    except Exception:  # noqa: BLE001 - 解析不了就退到名字口径，不静默判死
        return ""
    try:
        return str(_resolve(name) or "")
    except Exception:  # noqa: BLE001
        return ""


def _probe_candidates(s: dict, local_aliases: set[str]) -> list[dict]:
    """为一条注册表服务生成探测候选（按优先级，第一个有应答者胜）。

    每项 = {"url":..., "host_header":..., "scope": "local"/"remote", "kind": ...}
    scope 决定失败后算「观测受限」还是「真 DOWN」：本机目标连接失败是**服务真挂**，
    跨机目标连接失败才可能是 ACL 可见面问题（见 _probe_into 的 blind 判据）。
    ⚠ 可选 "timeout"：该服务**逐服务**覆盖的探针超时（注册表 probe_timeout_s），
      只给已知慢服务放宽（见下方注释）；缺省时用全局 PROBE_TIMEOUT_S。
    """
    scheme = "https" if str(s.get("protocol", "http")).lower() == "https" else "http"
    path = s.get("health_path", "/") or "/"
    local_port = s.get("local_port")
    vip_port = s.get("vip_port") or local_port
    host_field = str(s.get("host") or "")
    address = str(s.get("address") or "")
    vip = str(s.get("vip") or "")
    expose = s.get("expose")
    is_local = bool(host_field) and host_field in local_aliases

    # ⚠ 2026-12-23（口径修复·实测钉死）：按**服务**覆盖探针超时（注册表 probe_timeout_s）。
    #   为什么需要：doc-backup 的 127.0.0.1:18500 是**跨机 ssh -L 隧道**（unit-ops-01 → MBP），
    #   实测时延**双峰**：0.15s（对端醒着）↔ 1.16–2.02s（对端刚醒/负载高）；
    #   而全局 PROBE_TIMEOUT_S = 1.5s ⇒ 慢的那一档**被探针判成超时**。
    #   本机目标按既有口径「连不上 = 真 DOWN」（scope=local 不标观测受限）
    #   ⇒ 一次慢响应就报「真 DOWN 1 个：doc-backup」，
    #   而**同一时刻**的观测明细里它明明是 UP/200 ⇒ 这是**口径错配，不是服务宕机**。
    #   ⇒ 全局阈值**不动**（抬高会拖慢整轮 /api/observe，并同时放宽所有服务的死判）；
    #     改由注册表**逐服务**声明 probe_timeout_s，只有已知慢服务才放宽。
    svc_to = s.get("probe_timeout_s")
    try:
        svc_to = float(svc_to) if svc_to is not None else None
    except (TypeError, ValueError):
        svc_to = None
    if not svc_to or svc_to <= 0:
        svc_to = None

    def _c(url: str, host_header: str, scope: str, kind: str) -> dict:
        d = {"url": url, "host_header": host_header, "scope": scope, "kind": kind}
        if svc_to:
            d["timeout"] = svc_to
        return d

    if expose == "serve" and is_local:
        # serve 只绑回环 ⇒ 本机直接探回环真实端口（vip_port 是对外端口，本机不监听它）
        return [_c(f"{scheme}://127.0.0.1:{local_port}{path}", "", "local", "local-serve")]
    if expose == "serve" and vip:
        fqdn = f"{vip.removeprefix('svc:')}.{TAILNET_DOMAIN}"
        ip = _vip_ip(vip)
        if ip:
            # 按 VIP 的 100.x 字面量连（绕开 v6 优先 + 单位网 MagicDNS 缺失），
            # Host 头仍用 VIP 名（tailscaled 按目的地址路由，Host 走给后端 vhost 匹配）
            return [_c(f"{scheme}://{ip}:{vip_port}{path}", fqdn, "remote", "vip-ip")]
        return [_c(f"{scheme}://{fqdn}:{vip_port}{path}", fqdn, "remote", "vip-name")]
    if expose == "serve":
        tn = _node_tailnet_name(host_field, address)
        fqdn = f"{tn}.{TAILNET_DOMAIN}"
        # 远端「无 vip」的节点自有 serve（例：code-server-unit-mac-02 的 tailscale serve）：
        # 与 vip 分支同一理由 —— MagicDNS 名在 Linux(中枢)上 v6 优先、单位网节点可能缺 MagicDNS
        # ⇒ 优先按 100.x 字面量连（绕开解析），Host 头仍走 FQDN（tailscaled 按 Host 做 vhost 匹配，
        #   裸 IP 无 Host 头会被 serve 判 404）；字面量连不上再回落 FQDN URL。
        cands: list[dict] = []
        if address:
            cands.append(_c(f"{scheme}://{address}:{vip_port}{path}",
                            fqdn, "remote", "serve-node-ip"))
        cands.append(_c(f"{scheme}://{fqdn}:{vip_port}{path}", fqdn, "remote", "serve-node"))
        return cands
    # native：绑 tailnet IP
    if is_local:
        # 本机 native 可能只绑回环（ops-origin），也可能只绑 tailnet IP（fleet-ntfy）
        return [_c(f"{scheme}://127.0.0.1:{local_port}{path}", "", "local", "local-native-loopback"),
                _c(f"{scheme}://{address}:{local_port}{path}", "", "local", "local-native-tailnetip")]
    return [_c(f"{scheme}://{address}:{local_port}{path}", "", "remote", "native")]


def _services_health(offline: bool = False, timeout: float = PROBE_TIMEOUT_S) -> dict:
    """按注册表探测每个服务的健康。

    分三类呈现：served（经 serve 暴露）/ native（直连 tailnet）/ not_exposed（策略排除）。
    权威仍是注册表本身；本函数只做"现在是否活着"的观测，不改任何配置。
    """
    try:
        cfg = _toml_loads(SERVICE_REGISTRY.read_text(encoding="utf-8"))
    except Exception:
        return {"configured": False, "items": []}

    items = []
    maintenance = _maintenance_set()
    # 本机身份别名（access_name / tailnet_name / id 三个口径都收进来）
    local_aliases = _local_host_aliases()
    # ★ 两阶段探测（2026-12-13 修）：先生成待探列表，再**并行**探测。
    # 为什么必须并行：注册表已有 44 个服务，串行 × 4s 超时 = **最坏 176 秒**，
    # 实测把 /api/observe 卡到 45s+ 无响应（进程 SYN_SENT 挂在不可达的 9100）。
    # 而服务数只会继续增长 ⇒ 串行不可扩展。
    pending: list[tuple[dict, list[dict]]] = []
    for s in cfg.get("service", []):
        item = {
            "name": s.get("name"),
            "host": s.get("host"),
            "port": s.get("local_port"),
            "expose": s.get("expose"),
            "tier": s.get("tier"),
            # expected="stopped" 表示该服务按设计日常停服（如 T1 备用中枢）。
            # 探测不到时标 STOPPED_DESIGN 而非 DOWN：这不是故障，不该进"需关注"。
            "expected": s.get("expected"),
            "vip": s.get("vip"),
            "state": "UNKNOWN",
            "http": None,
            "latency_ms": None,
        }
        if offline or s.get("expose") == "none":
            item["state"] = "NOT_EXPOSED" if s.get("expose") == "none" else "UNKNOWN"
            items.append(item)
            continue
        # 探测地址：统一走 _probe_candidates（四条口径错配的修法都在那个函数里）
        cands = _probe_candidates(s, local_aliases)
        items.append(item)
        pending.append((item, cands))

    def _probe_into(pair: tuple[dict, list[dict]]) -> None:
        item, cands = pair
        t0 = time.time()
        last_exc: Exception | None = None
        for cand in cands:
            url = cand["url"]
            # ⚠ 2026-12-23：逐服务覆盖的超时优先（注册表 probe_timeout_s），缺省用全局。
            #   覆盖只放宽**已知慢服务**，不放宽「真挂」的整体判定口径。
            cand_timeout = cand.get("timeout") or timeout
            try:
                req = urllib.request.Request(url)
                if cand.get("host_header"):
                    # Host 头走 VIP 名：tailscaled 按**目的地址**路由，Host 交给后端做 vhost 匹配
                    req.add_header("Host", cand["host_header"])
                with _NO_PROXY.open(req, timeout=cand_timeout) as resp:
                    resp.read(256)
                    item.update(state="UP", http=resp.status,
                                latency_ms=round((time.time() - t0) * 1000, 1),
                                probe_scope=cand["scope"], probe_kind=cand["kind"],
                                probe_target=url)
                    return
            except urllib.error.HTTPError as exc:
                # 401/403 说明服务活着只是要认证 —— 仍算 UP（诚实标注需要凭证）
                # 421 Misdirected Request 说明服务在应答但 Host 白名单拒绝。
                # 2026-12-14 追加 404/502：实测两条 VIP
                #   omlx-gateway-mac04 → 404（后端路径不对，但 serve 在应答）
                #   cockpit            → 502（serve 在，后端临时不可用）
                # 都说明**该 VIP 的 serve 层在应答** ⇒ 服务面不是全黑。
                # 但 502 表示后端确实有问题 ⇒ 标 UP_DEGRADED 比 UP 诚实。
                # ⚠ 2026-12-23：HTTP 层有应答 ⇒ 该候选**终局**（服务在应答），
                #   不再试下一个候选 —— 换候选只会把真应答掩盖成别的形态。
                # ⚠ 2026-12-23：3xx 也算「服务在应答」（仓内既有口径：302 = alive）。
                #   配合 _NoRedirectHandler（探针不跟随重定向）⇒ 302 会以 HTTPError 形式
                #   落到这里，而不是被 urllib 跟到未监听端口后变成假失败。
                alive = exc.code in (401, 403, 421, 404) or 300 <= exc.code < 400
                if not alive and item.get("expected") == "stopped":
                    item.update(state="STOPPED_DESIGN", http=exc.code,
                                latency_ms=round((time.time() - t0) * 1000, 1),
                                probe_scope=cand["scope"], probe_kind=cand["kind"],
                                probe_target=url)
                else:
                    if exc.code == 502:
                        # serve 层在、后端不通 ⇒ 降级而非全黑
                        item.update(state="UP_DEGRADED", http=exc.code,
                                    latency_ms=round((time.time() - t0) * 1000, 1),
                                    probe_scope=cand["scope"], probe_kind=cand["kind"],
                                    probe_target=url,
                                    note="serve 在应答但后端 502（后端临时不可用）")
                    else:
                        item.update(state="UP_AUTH" if alive else "DOWN", http=exc.code,
                                    latency_ms=round((time.time() - t0) * 1000, 1),
                                    probe_scope=cand["scope"], probe_kind=cand["kind"],
                                    probe_target=url)
                        if alive and 300 <= exc.code < 400:
                            item["note"] = "3xx 重定向（服务在应答；探针不跟随跳转）"
                return
            except Exception as exc:
                # 连接层失败（refused/超时/DNS 失败）⇒ 换下一个候选继续试
                last_exc = exc
                continue
        # 全部候选都失败 ⇒ 才是「受限」或「真挂」
        exc = last_exc
        if item.get("expected") == "stopped":
            item.update(state="STOPPED_DESIGN",
                        latency_ms=round((time.time() - t0) * 1000, 1))
        else:
            # ⚠ 区分"服务挂了"与"观测者权限不够"（2026-12-13 实测）：
            # 抽验 control-01:1234 / studio-01:3425 ——
            #   **从 MBP 探 OPEN，从枢纽(tag:hub) 探 closed**
            # ⇒ 是 ACL 可见面差异，不是服务宕机。
            # 把"枢纽探不到"直接读成 DOWN 会产生大量假阳性。
            # 判据：URLError 且底层是 ConnectionRefused/超时 ⇒ 标 OBSERVER_BLIND
            #       （观察受限），而不是 DOWN。
            name = type(exc).__name__ if exc is not None else "Unknown"
            reason = str(getattr(exc, "reason", "") or exc or "").lower()
            # VIP 服务的探测失败**一律**按观测受限处理（2026-12-14）：
            # VIP 名走 tailscaled 内部路由，能否解析/连上取决于**观测点**的
            # ACL 与 MagicDNS 状态，与后端服务健康无关。
            # 实测：alerts 从 MBP 探 200，从枢纽(tag:hub) 探 URLError。
            is_vip = bool(item.get("vip"))
            # 2026-12-14 追加 TimeoutError：control-01:1234 实测抛 TimeoutError
            # （ACL 对 tag:hub 不放行该端口），同样是**观测受限**不是服务坏。
            # ⚠ 2026-12-23 追加 scope 判据：**观测受限只对跨机目标成立**。
            #   本机目标（scope=local）连不上 = 服务真挂 —— ACL 管不到自己，
            #   再标「观测受限」会把真挂洗成看不见（实测 fleet-ntfy 曾被这样洗过）。
            scope = cands[-1]["scope"] if cands else "remote"
            blind = scope == "remote" and (is_vip or (name in ("URLError", "TimeoutError") and any(
                k in reason for k in ("refused", "timed out", "timeout", "unreachable"))))
            # ★ 状态仍是 DOWN（连接确实失败了，不能掩饰），
            #   但补 `observer_blind` 标记 + note，说明"可能是权限不是宕机"。
            #   为什么不直接把 state 改成 OBSERVER_BLIND：
            #   那样会掩盖"连接确实失败"这个事实，且破坏既有 STOPPED_DESIGN/DOWN 口径
            #   （实测导致 test_stopped_service_connection_error_is_not_down 失败）。
            item.update(state="DOWN", error=name,
                        latency_ms=round((time.time() - t0) * 1000, 1),
                        probe_scope=scope,
                        probe_kind=cands[-1]["kind"] if cands else "",
                        probe_target=cands[-1]["url"] if cands else "")
            if blind:
                item["observer_blind"] = True
                item["note"] = (
                    "本观测点(tag:ops)到该目标连接被拒/超时 —— 可能是 ACL "
                    "可见面限制而非服务宕机。请从成员侧(autogroup:member)复核后再定性。"
                )

    if pending:
        # 线程池并发；上限 24 避免把本机 fd/连接打满
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(PROBE_WORKERS, len(pending))) as ex:
            list(ex.map(_probe_into, pending))

    # 维护窗口：服务被显式标注为维护中时，探测失败不算异常
    for item in items:
        if item.get("state") == "DOWN" and item.get("name") in maintenance:
            item["state"] = "MAINTENANCE"
    return {"configured": True, "items": items}


def build_snapshot(offline: bool = False) -> dict:
    now = time.time()
    if not offline and _CACHE["data"] is not None and now - _CACHE["at"] < 5:
        return _CACHE["data"]

    st = _read_json(STATE / "state.json") or {}
    hosts = st.get("hosts") or {}
    up = sum(1 for h in hosts.values() if isinstance(h, dict) and h.get("state") == "up")
    age = (now - st.get("ts", 0)) if st.get("ts") else None

    # 采集异常分类：区分"真离线"与"采集通道故障"，避免把盲区误读成宕机。
    anomalies: dict[str, list[str]] = {}
    for hid, h in hosts.items():
        if not isinstance(h, dict) or h.get("state") == "up":
            continue
        marker = h.get("observation_result") or h.get("state") or "unknown"
        anomalies.setdefault(str(marker), []).append(hid)

    services = {}
    for name, url in UPSTREAM.items():
        services[name] = {"up": None, "http": None, "latency_ms": None} if offline else _probe(url)

    snap = {
        "observed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "ts": now,
        "device": {
            "collector": st.get("collector"),
            "total": len(hosts),
            "up": up,
            "down": len(hosts) - up,
            "age_s": None if age is None else round(age, 1),
            "stale": bool(st.get("stale")) if st else None,
            "anomalies": {k: {"count": len(v), "hosts": sorted(v)[:8]} for k, v in anomalies.items()},
        },
        "services": services,
        "slo": _slo(),
        "jobs": {} if offline else _jobs(),
        "alerts": _alerts(),
        "schedule": _cron(),
        "network": {"ok": False, "error": "offline"} if offline else _tailscale(),
        "services_registry": _services_health(offline=offline),
        "inventory": _service_inventory(),
        "task_inventory": _task_inventory(),
        "access": _access_summary(),
    }
    if not offline:
        _CACHE.update(at=now, data=snap)
    return snap


# ── 单页前端 ────────────────────────────────────────────────────────────
PAGE = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>运维中枢 · 体系实时观察台</title>
<style>
:root{--bg:#0d1117;--panel:#161b22;--line:#30363d;--fg:#c9d1d9;--dim:#8b949e;
--ok:#3fb950;--warn:#d29922;--crit:#f85149;--accent:#58a6ff}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 -apple-system,"SF Mono",monospace}
header{display:flex;align-items:center;gap:16px;padding:14px 20px;border-bottom:1px solid var(--line);background:var(--panel)}
h1{font-size:15px;margin:0;font-weight:600}
.pill{padding:3px 10px;border-radius:999px;font-size:12px;border:1px solid var(--line)}
.pill.ok{color:var(--ok);border-color:var(--ok)}
.pill.warn{color:var(--warn);border-color:var(--warn)}
.pill.crit{color:var(--crit);border-color:var(--crit)}
.pill.dim{color:var(--dim)}
.spacer{flex:1}
main{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:14px;padding:16px 20px}
section{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:14px 16px}
h2{font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:var(--dim);margin:0 0 10px}
.row{display:flex;justify-content:space-between;padding:4px 0;border-bottom:1px dashed #21262d}
.row:last-child{border-bottom:none}
.k{color:var(--dim)}
.v{font-variant-numeric:tabular-nums}
.big{font-size:26px;font-weight:600}
ul{margin:6px 0 0;padding-left:18px}
li{margin:2px 0}
.foot{padding:10px 20px;color:var(--dim);font-size:12px;border-top:1px solid var(--line)}
</style></head><body>
<header>
  <h1>◉ 运维中枢 · 体系实时观察台</h1>
  <span id="p-overall" class="pill dim">加载中</span>
  <span class="spacer"></span>
  <span id="p-age" class="pill dim">—</span>
</header>
<main>
  <section><h2>设备（fleet-ops 采集）</h2><div id="dev"></div></section>
  <section><h2>中枢服务</h2><div id="svc"></div></section>
  <section><h2>服务注册（Tailscale）</h2><div id="svcreg"></div></section>
  <section><h2>服务发现对账（事实 × 登记）</h2><div id="inv"></div></section>
  <section><h2>任务对账（预期 × 实际执行）</h2><div id="tasks"></div></section>
  <section><h2>SLO</h2><div id="slo"></div></section>
  <section><h2>作业（近 1 小时）</h2><div id="jobs"></div></section>
  <section><h2>告警</h2><div id="alerts"></div></section>
  <section><h2>调度与网络</h2><div id="sched"></div></section>
  <section><h2>访问量（不记 IP/UA）</h2><div id="access"></div></section>
</main>
<div class="foot">只读聚合 · 10 秒刷新 · 所有数据来自既有权威（fleet-ops / Tailscale / cron），本页不持有权威</div>
<script>
const $=id=>document.getElementById(id);
const row=(k,v,cls='')=>`<div class="row"><span class="k">${k}</span><span class="v ${cls}">${v}</span></div>`;
const esc=s=>String(s??'—').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function setPill(el,txt,cls){el.className='pill '+cls;el.textContent=txt}
async function tick(){
  try{
    const r=await fetch('/api/observe',{cache:'no-store'});
    const d=await r.json();
    // 设备
    const dv=d.device||{};
    $('dev').innerHTML=row('采集器',esc(dv.collector))+row('主机总数',esc(dv.total))
      +row('在线',esc(dv.up),'ok')+row('离线',esc(dv.down),dv.down>0?'warn':'')
      +row('数据新鲜度',(dv.age_s??'—')+' 秒',(dv.age_s>300)?'crit':'ok');
    const an=dv.anomalies||{};
    const anKeys=Object.keys(an);
    if(anKeys.length){
      let ah='<div style="margin-top:8px"><span class="k">采集异常分类：</span><ul>';
      for(const k of anKeys){
        const a=an[k];
        ah+=`<li><b>${esc(k)}</b> ×${a.count} — ${esc((a.hosts||[]).join(', '))}${a.count>(a.hosts||[]).length?' …':''}</li>`;
      }
      $('dev').innerHTML+=ah+'</ul></div>';
    }
    // 服务
    let svc='';
    for(const [n,s] of Object.entries(d.services||{})){
      const ok=s.up===true;
      svc+=row(n,`${ok?'UP':'DOWN'} · ${s.latency_ms??'—'}ms`,ok?'ok':'crit');
    }
    $('svc').innerHTML=svc||'<div class="k">无数据</div>';
    // SLO
    const sl=d.slo||{};
    const nv=(sl.violations||[]).length;
    $('slo').innerHTML=row('评估性质',esc(sl.nature))+row('采样数',esc(sl.samples))
      +row('最近采样',(sl.last_sample_age_s??'—')+' 秒前')
      +row('违约项',nv,nv?'crit':'ok')
      +(nv?`<ul>${sl.violations.map(v=>`<li>${esc(v)}</li>`).join('')}</ul>`:'');
    // 作业
    let jb='';
    for(const [j,a] of Object.entries(d.jobs||{})){
      const pct=a.rate==null?'—':(a.rate*100).toFixed(0)+'%';
      jb+=row(j,`${pct} (${a.ok}/${a.ok+a.fail})`,a.rate!=null&&a.rate<0.99?'warn':'');
    }
    $('jobs').innerHTML=jb||'<div class="k">近 1 小时无记录</div>';
    // 告警
    const al=d.alerts||{};
    let sev='';
    for(const [s,c] of Object.entries(al.by_severity||{})) sev+=`${esc(s)}=${c} `;
    $('alerts').innerHTML=row('总数',esc(al.total))+row('近 1h 投递',esc(al.recent_1h))
      +row('投递失败',esc(al.delivery_failed),al.delivery_failed?'warn':'')
      +row('按严重度',esc(sev||'—'));
    // 服务注册（Tailscale 注册表）
    const sr=d.services_registry||{};
    if(sr.configured){
      const items=sr.items||[];
      const up=items.filter(x=>x.state==='UP'||x.state==='UP_AUTH').length;
      const down=items.filter(x=>x.state==='DOWN').length;
      const stopped=items.filter(x=>x.state==='STOPPED_DESIGN').length;
      const maint=items.filter(x=>x.state==='MAINTENANCE').length;
      let h=row('注册服务',items.length)+row('在线',up,'ok')+row('离线',down,down?'crit':'');
      if(stopped) h+=row('设计停服',stopped+' 项（非故障）');
      if(maint) h+=row('维护窗口',maint+' 项（已标注，不告警）');
      const off=items.filter(x=>x.state==='DOWN'||x.state==='UP_AUTH');
      if(off.length){
        h+='<div style="margin-top:8px"><span class="k">需关注：</span><ul>';
        for(const x of off){
          const tag=x.state==='UP_AUTH'?'(需认证)':'(不可达)';
          h+=`<li>${esc(x.name)} · ${esc(x.host)}:${esc(x.port)} ${tag}</li>`;
        }
        h+='</ul></div>';
      }
      $('svcreg').innerHTML=h;
    } else {
      $('svcreg').innerHTML='<div class="k">未配置注册表</div>';
    }
    // 服务发现对账（事实 × 登记）
    const inv=d.inventory||{};
    if(inv.available){
      let ih=row('节点',(inv.nodes_scanned??0)+'/'+(inv.nodes_total??0))
        +row('已登记且在线',inv.ok,'ok')
        +row('未登记(新服务)',inv.unregistered,inv.unregistered?'warn':'')
        +row('已登记但缺失',inv.missing,inv.missing?'crit':'')
        +row('设计停服',inv.by_design)
        +row('不可达节点',inv.unreachable,inv.unreachable?'warn':'')
        +row('生成于',esc((inv.generated_at||'').replace('T',' ').replace('Z',' UTC')));
      if((inv.top_unregistered||[]).length){
        ih+='<div style="margin-top:8px"><span class="k">未登记（在跑但没登记）：</span><ul>'
          +inv.top_unregistered.map(x=>`<li>${esc(x.node)} :${esc(x.port)} ${esc(x.name||'')} · ${esc(x.exposed_via||'loopback')}</li>`).join('')
          +'</ul></div>';
      }
      if((inv.top_missing||[]).length){
        ih+='<div style="margin-top:8px"><span class="k crit">已登记但没有监听：</span><ul>'
          +inv.top_missing.map(x=>`<li>${esc(x.node)} :${esc(x.port)} ${esc(x.name||'')}</li>`).join('')
          +'</ul></div>';
      }
      $('inv').innerHTML=ih;
    } else {
      $('inv').innerHTML='<div class="k">'+esc(inv.note||'未生成对账结果')+'</div>';
    }
    // 任务对账（预期 × 实际执行）
    const ti=d.task_inventory||{};
    if(ti.available){
      const c=ti.counts||{};
      let th=row('作业总数',ti.jobs_total??0)
        +row('正常',c.OK??0,'ok')
        +row('停滞 STALLED',c.STALLED??0,(c.STALLED?'crit':''))
        +row('现在失败 FAILING',c.FAILING??0,(c.FAILING?'crit':''))
        +row('抖动 DEGRADED',c.DEGRADED??0,(c.DEGRADED?'warn':''))
        +row('生成于',esc((ti.generated_at||'').replace('T',' ').replace('Z',' UTC')));
      if((ti.stalled||[]).length){
        th+='<div style="margin-top:8px"><span class="k crit">停滞（预期在跑但没动静）：</span><ul>'
          +ti.stalled.map(x=>`<li>${esc(x.job)} · runs=${esc(x.runs)}</li>`).join('')+'</ul></div>';
      }
      if((ti.failing||[]).length){
        th+='<div style="margin-top:8px"><span class="k crit">持续失败：</span><ul>'
          +ti.failing.map(x=>`<li>${esc(x.job)} · ${esc(x.fails)}/${esc(x.runs)} = ${Math.round((x.fail_rate||0)*100)}%</li>`).join('')+'</ul></div>';
      }
      $('tasks').innerHTML=th;
    } else {
      $('tasks').innerHTML='<div class="k">'+esc(ti.note||'未生成对账结果')+'</div>';
    }
    // 访问量
    const ac=d.access||{};
    if(ac.days_recorded!==undefined){
      $('access').innerHTML=row('今日访问',(ac.today_total??0)+' 次')
        +row('近 7 天',(ac.last7_total??0)+' 次')
        +row('记录天数',(ac.days_recorded??0)+' 天')
        +row('说明',esc(ac.note||''));
    }
    const sc=d.schedule||{},nw=d.network||{};
    $('sched').innerHTML=row('cron 作业',esc(sc.entries)+(sc.ok?'':' (读取失败)'))
      +row('Tailnet peers',esc(nw.peers??'—'))
      +row('peers 在线',esc(nw.peers_online??'—'))
      +row('本机标签',esc((nw.tags||[]).join(',')||'—'));
    // 总体
    const svcDown=Object.values(d.services||{}).some(s=>s.up!==true);
    const stale=(dv.age_s??0)>300;
    if(svcDown) setPill($('p-overall'),'服务异常','crit');
    else if(nv>0||stale) setPill($('p-overall'),'需关注','warn');
    else setPill($('p-overall'),'运行正常','ok');
    $('p-age').className='pill dim';
    $('p-age').textContent=new Date().toLocaleTimeString();
  }catch(e){
    setPill($('p-overall'),'取数失败','crit');
  }
}
tick();setInterval(tick,10000);
</script></body></html>"""


def make_handler(offline: bool = False):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: bytes, media: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", media)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_GET(self) -> None:
            path = self.path.split("?")[0]
            # 访问计数：不记 IP/UA，只记天数/入口/次数（L4「真实用户使用」量化）
            _access_bump(path)
            if path in ("/", "/index.html"):
                self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
                return
            if path == "/healthz":
                # 极轻量：不构建快照。服务自检必须用这个，
                # 否则 /api/observe 会嵌套调用自身导致死锁。
                self._send(200, b"ok\n", "text/plain; charset=utf-8")
                return
            if path == "/api/observe":
                snap = build_snapshot(offline=offline)
                self._send(200, json.dumps(snap, ensure_ascii=False, sort_keys=True).encode("utf-8"),
                           "application/json; charset=utf-8")
                return
            self._send(404, b"Not Found\n", "text/plain; charset=utf-8")

        def log_message(self, format: str, *args: object) -> None:  # 静默
            pass

    return Handler


def main() -> int:
    ap = argparse.ArgumentParser(description="运维中枢体系实时观察台")
    ap.add_argument("--port", type=int, default=18634)
    # 默认回环（保持既有行为）。备用机做网关主备后端时才需要改。
    ap.add_argument("--host", default="127.0.0.1",
                    help="绑定地址；默认 127.0.0.1。备用机主备场景可用 tailnet IP")
    ap.add_argument("--offline", action="store_true", help="不做上游探测（测试用）")
    args = ap.parse_args()

    # 绑定地址可配（默认仍是 127.0.0.1，行为不变）。
    # 为什么需要：备用机(unit-mac-04)只有绑 tailnet IP 才能做网关主备后端，
    # 而它此前硬编码回环 ⇒ 网关永远探不到 ⇒ 主备切换无从谈起。
    # ⚠ 绑 0.0.0.0 仅应在已由 tailscale serve / 网关挡住的机器上使用。
    bind = getattr(args, "host", "127.0.0.1")
    with ThreadingHTTPServer((bind, args.port), make_handler(offline=args.offline)) as srv:
        print(f"ops-console (read-only): http://{bind}:{srv.server_port}/", flush=True)
        srv.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
