#!/usr/bin/env python3
"""HawkUI-Fleet 后端 — 个人多机运维面板服务。

数据源(全部只读):
  - ~/.local/state/fleet-ops/state.json     采集器产出的实时快照(25 台机器)
  - ~/.local/state/fleet-ops/history.jsonl  指标历史序列
  - ~/.local/state/fleet-ops/alerts.json    fleet-ops 自带告警状态
  - tailscale status --json                 网络拓扑
  - ~/Project/fleet-ops/inventory/hosts.toml  机器清单 SSOT(ssh 别名/tailnet 名)

自身状态只写 hawkui/ 目录(config.json),绝不污染 fleet-ops 的状态文件。

运行:  uv run server.py   (默认 http://localhost:3000)
"""

from __future__ import annotations

import asyncio
import fnmatch
import json
import secrets
import sys
import time
import tomllib
from pathlib import Path

from aiohttp import web, WSMsgType

HAWKUI_DIR = Path(__file__).resolve().parent
FLEET_STATE = Path.home() / ".local/state/fleet-ops"
INVENTORY_PATH = Path.home() / "Project/fleet-ops/inventory/hosts.toml"
WEB_DIR = HAWKUI_DIR / "web"
CONFIG_PATH = HAWKUI_DIR / "config.json"

STALE_AFTER = 15 * 60  # 与 fleet-ops 采集周期对齐:超过 15 分钟视为过期

DEFAULT_CONFIG = {
    "port": 3000,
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
    # 用户自定义告警阈值(在 fleet-ops 自带 breaches 之上叠加)
    "thresholds": [
        {"metric": "cpu_used_pct", "op": ">", "value": 80, "for_minutes": 5, "severity": "warn"},
        {"metric": "mem_used_pct", "op": ">", "value": 90, "for_minutes": 10, "severity": "warn"},
        {"metric": "disk_used_pct", "op": ">", "value": 90, "for_minutes": 0, "severity": "crit"},
        {"metric": "load_per_core", "op": ">", "value": 2.0, "for_minutes": 15, "severity": "warn"},
    ],
}

# ───────────────────────── 配置 ─────────────────────────


def load_config() -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))  # deep copy
    if CONFIG_PATH.exists():
        try:
            saved = json.loads(CONFIG_PATH.read_text())
            for k, v in saved.items():
                if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                    cfg[k].update(v)
                else:
                    cfg[k] = v
        except (json.JSONDecodeError, OSError):
            pass
    if not cfg["exec"]["token"]:
        cfg["exec"]["token"] = secrets.token_hex(16)
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2))
    return cfg


CONFIG = load_config()

# ───────────────────────── fleet-ops 数据读取 ─────────────────────────

_cache: dict = {"state_mtime": 0.0, "state": None}


def read_state() -> dict:
    """读 state.json,带 mtime 缓存。"""
    p = FLEET_STATE / "state.json"
    try:
        mtime = p.stat().st_mtime
    except OSError:
        return _cache["state"] or {"ts": 0, "hosts": {}}
    if mtime != _cache["state_mtime"] or _cache["state"] is None:
        try:
            _cache["state"] = json.loads(p.read_text())
            _cache["state_mtime"] = mtime
        except (json.JSONDecodeError, OSError):
            pass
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
    """对当前快照 + 历史序列评估用户阈值。for_minutes>0 时要求持续超标。"""
    state = read_state()
    hosts: dict = state.get("hosts", {})
    hist = read_history(hours=2) if any(t.get("for_minutes", 0) > 0 for t in CONFIG["thresholds"]) else []
    alerts: list[dict] = []
    for t in CONFIG["thresholds"]:
        metric, op, val = t["metric"], t["op"], t["value"]
        mins = t.get("for_minutes", 0)
        for hid, h in hosts.items():
            v = h.get(metric)
            if not isinstance(v, (int, float)):
                continue
            over = v > val if op == ">" else (v < val if op == "<" else False)
            if not over:
                continue
            if mins > 0:
                cutoff = time.time() - mins * 60
                series = [
                    r[hid][metric] for r in hist
                    if r.get("ts", 0) >= cutoff
                    and isinstance(r.get(hid), dict)
                    and isinstance(r[hid].get(metric), (int, float))
                    and (r[hid][metric] > val if op == ">" else r[hid][metric] < val)
                ]
                # 无历史数据时退化为"当前值超标即报"(首轮兜底)
                if series and len(series) < max(2, int(mins / 5)):
                    continue
            alerts.append({
                "host": hid, "metric": metric, "value": v, "op": op,
                "threshold": val, "for_minutes": mins,
                "severity": t.get("severity", "warn"), "ts": time.time(),
            })
    return alerts


def host_status(h: dict) -> str:
    """up / down / stale / warn / crit — crit>warn>down 优先。"""
    if h.get("state") != "up":
        return "down"
    b = h.get("breaches") or {}
    if any(v == "crit" for v in b.values() if isinstance(v, str)):
        return "crit"
    if any(v == "warn" for v in b.values() if isinstance(v, str)):
        return "warn"
    return "up"


def build_snapshot() -> dict:
    state = read_state()
    age = time.time() - state.get("ts", 0) if state.get("ts") else 1e9
    hosts = {
        hid: {
            **h, "status": host_status(h),
            "ssh_alias": resolve_ssh_alias(hid),
        } for hid, h in state.get("hosts", {}).items()
    }
    return {
        "type": "snapshot",
        "ts": state.get("ts", 0),
        "collector": state.get("collector", ""),
        "age_s": round(age, 1),
        "stale": age > STALE_AFTER,
        "hosts": hosts,
        "fleet_alerts": read_fleet_alerts(),
        "custom_alerts": evaluate_thresholds(),
        "thresholds": CONFIG["thresholds"],
    }


# ───────────────────────── tailscale 拓扑 ─────────────────────────

_topo_cache: dict = {"at": 0.0, "data": None}


async def build_topology() -> dict:
    now = time.time()
    if _topo_cache["data"] is not None and now - _topo_cache["at"] < 60:
        return _topo_cache["data"]
    peers, self_info = {}, {}
    try:
        proc = await asyncio.create_subprocess_exec(
            "tailscale", "status", "--json",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=15)
        data = json.loads(out.decode() or "{}")
        peers = data.get("Peer", {})
        self_info = data.get("Self", {}) or {}
    except (OSError, json.JSONDecodeError, asyncio.TimeoutError):
        pass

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
    self_id = next((hid for hid, inv in INVENTORY.items()
                    if inv.get("tailnet_name", "").rstrip(".") == self_info.get("DNSName", "").rstrip(".")
                    or self_info.get("HostName") in (inv.get("aliases") or [])), None)
    hub_id = self_id or "control-01"

    for hid, inv in INVENTORY.items():
        p = match_peer(inv)
        h = state.get("hosts", {}).get(hid, {})
        nodes.append({
            "id": hid, "name": hid, "zone": inv.get("zone", h.get("zone", "?")),
            "tier": inv.get("tier", h.get("tier", "?")), "role": inv.get("role", ""),
            "status": host_status(h) if h else "unknown",
            "on_tailnet": p is not None,
            "online": bool(p and p.get("Online")) if p else (h.get("state") == "up"),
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
            "tailnet_peers": len(peers), "ts": now}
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


async def watcher_loop():
    """1s 轮询 state.json mtime;变化即广播快照(<2s 刷新硬指标)。告警状态变化也推。"""
    global _last_alert_sig
    last_mtime = 0.0
    while True:
        try:
            mtime = (FLEET_STATE / "state.json").stat().st_mtime
        except OSError:
            mtime = 0.0
        if mtime != last_mtime:
            last_mtime = mtime
            snap = build_snapshot()
            await broadcast(snap)
            sig = json.dumps(sorted(
                (a["host"], a["metric"], a["severity"]) for a in snap["custom_alerts"]))
            if sig != _last_alert_sig:
                _last_alert_sig = sig
                await broadcast({"type": "alerts", "custom_alerts": snap["custom_alerts"]})
        await asyncio.sleep(1)


# ───────────────────────── HTTP handlers ─────────────────────────


async def h_overview(request):
    return web.json_response(build_snapshot())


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


async def h_topology(request):
    return web.json_response(await build_topology())


async def h_alerts_config_get(request):
    return web.json_response({"thresholds": CONFIG["thresholds"],
                              "exec_enabled": CONFIG["exec"]["enabled"]})


async def h_alerts_config_put(request):
    body = await request.json()
    th = body.get("thresholds")
    if not isinstance(th, list):
        return web.json_response({"error": "thresholds must be a list"}, status=400)
    valid_metrics = {"cpu_used_pct", "mem_used_pct", "disk_used_pct", "load_per_core",
                     "swap_used_pct", "net_rx_kbps", "net_tx_kbps", "probe_ms"}
    for t in th:
        if not isinstance(t, dict) or t.get("metric") not in valid_metrics \
                or t.get("op") not in (">", "<") \
                or not isinstance(t.get("value"), (int, float)):
            return web.json_response({"error": f"bad threshold: {t!r}"}, status=400)
    CONFIG["thresholds"] = th
    CONFIG_PATH.write_text(json.dumps(CONFIG, ensure_ascii=False, indent=2))
    await broadcast(build_snapshot())
    return web.json_response({"ok": True, "thresholds": CONFIG["thresholds"]})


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


def make_app() -> web.Application:
    app = web.Application()
    app.router.add_get("/", h_index)
    app.router.add_get("/api/overview", h_overview)
    app.router.add_get("/api/history", h_history)
    app.router.add_get("/api/topology", h_topology)
    app.router.add_get("/api/alerts-config", h_alerts_config_get)
    app.router.add_put("/api/alerts-config", h_alerts_config_put)
    app.router.add_post("/api/exec/preview", h_exec_preview)
    app.router.add_post("/api/exec", h_exec)
    app.router.add_get("/ws", h_ws)
    app.router.add_static("/", WEB_DIR)
    return app


async def main():
    app = make_app()
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", CONFIG["port"])
    await site.start()
    print(f" HawkUI-Fleet  http://localhost:{CONFIG['port']}"
          f"  (exec={'on' if CONFIG['exec']['enabled'] else 'OFF'})", flush=True)
    await watcher_loop()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
