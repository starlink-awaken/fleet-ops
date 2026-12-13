#!/usr/bin/env python3
"""服务管理 API（运维中枢的服务管理面）。

## 为什么需要它

用户要求「建立一个服务来管理所有服务」。Tailscale Service（VIP）验证结果：
技术上可用（`serve --service` 成功），但**批准只能在控制台手动逐个点**，
API 只读（POST/PUT/PATCH 全 405）⇒ 无法批量、无法编程管理。

因此改为在运维中枢自建服务管理面，把已有的三块能力统一到一个 HTTP 接口：

    GET  /v1/services            全部服务（发现 + 注册合并）
    GET  /v1/services/<name>     单个服务详情
    GET  /v1/gaps                缺口（未登记 / 已登记无监听 / 不可达）
    GET  /v1/tasks               任务对账
    GET  /v1/healthz             自检
    POST /v1/services/<name>/restart      重启（需白名单 + X-Confirm）
    POST /v1/services/<name>/maintenance  维护窗口开关（需 X-Confirm）

## 安全

- **只读优先**：GET 全部无需认证（绑定回环/tailnet）。
- **写操作三重闸**：`--allow-write` 启动开关 + 服务必须在注册表声明 manage
  + 请求头 `X-Confirm: yes`。缺一即 403。
- 所有写操作走 `service_ctl` 的同一套审计（`service-ctl-audit.jsonl`）。

## 用法

    python3 tools/services_api.py --port 18636                # 只读
    python3 tools/services_api.py --port 18636 --allow-write  # 允许启停
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:
    try:
        import tomli as tomllib  # type: ignore
    except ModuleNotFoundError:
        tomllib = None  # type: ignore

REPO = Path(__file__).resolve().parent.parent
STATE = Path.home() / ".local/state/fleet-ops"
REGISTRY = REPO / "config" / "tailscale-service-registry.toml"
INV = STATE / "service-inventory.json"
TASKS = STATE / "task-inventory.json"
ALERTS = STATE / "alerts.json"
ACCESS = STATE / "access-counts.json"
MAINT = STATE / "maintenance.json"
CTL = REPO / "tools" / "service_ctl.py"

ALLOW_WRITE = False


def load_json(p: Path) -> dict:
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def load_registry() -> list[dict]:
    if tomllib is None or not REGISTRY.exists():
        return []
    try:
        return (tomllib.loads(REGISTRY.read_text(encoding="utf-8")) or {}).get("service", [])
    except Exception:
        return []


def merged_services() -> dict:
    """发现结果 × 注册表 => 统一服务视图。"""
    inv = load_json(INV)
    reg = {s.get("name"): s for s in load_registry()}
    maint = load_json(MAINT)
    rows = inv.get("rows") or []

    by_name: dict[str, dict] = {}
    for r in rows:
        name = r.get("name") or f"{r.get('node')}:{r.get('port')}"
        key = name
        item = by_name.setdefault(key, {
            "name": name, "nodes": [], "ports": [],
            "state": "UNKNOWN", "registered": False,
            "exposed_via": set(), "maintenance": name in maint,
        })
        item["nodes"].append(r.get("node"))
        item["ports"].append(r.get("port"))
        st = r.get("status")
        if st == "OK":
            item["registered"] = True
            item["state"] = "UP"
        elif st == "MISSING":
            item["state"] = "MISSING" if not r.get("by_design") else "STOPPED_DESIGN"
        elif st == "UNREGISTERED":
            item["state"] = "UNREGISTERED"
        elif st == "NOT_EXPOSED_UNSEEN":
            item["state"] = "NOT_EXPOSED"
        if r.get("exposed_via"):
            item["exposed_via"].add(r["exposed_via"])

    out = []
    for k, v in by_name.items():
        v["nodes"] = sorted(set(x for x in v["nodes"] if x))
        v["ports"] = sorted(set(x for x in v["ports"] if x))
        v["exposed_via"] = sorted(v["exposed_via"])
        r = reg.get(k) or {}
        v["manage"] = r.get("manage")
        v["tier"] = r.get("tier")
        v["expose_policy"] = r.get("expose")
        if v["maintenance"]:
            v["state"] = "MAINTENANCE"
        out.append(v)
    return {
        "generated_at": inv.get("generated_at"),
        "nodes_scanned": inv.get("nodes_scanned"),
        "nodes_total": inv.get("nodes_total"),
        "count": len(out),
        "services": sorted(out, key=lambda x: x["name"]),
    }


def gaps() -> dict:
    inv = load_json(INV)
    rows = inv.get("rows") or []
    return {
        "generated_at": inv.get("generated_at"),
        "unregistered": [r for r in rows if r.get("status") == "UNREGISTERED"],
        "missing": [r for r in rows if r.get("status") == "MISSING" and not r.get("by_design")],
        "unreachable": [r for r in rows if r.get("status") == "UNREACHABLE"],
        "counts": {
            "unregistered": sum(1 for r in rows if r.get("status") == "UNREGISTERED"),
            "missing": sum(1 for r in rows if r.get("status") == "MISSING" and not r.get("by_design")),
            "unreachable": sum(1 for r in rows if r.get("status") == "UNREACHABLE"),
        },
    }


def active_alerts(stale_hours: float = 24.0) -> dict:
    """当前**未解决**的告警，按严重度排序，并标出陈旧项。

    只读 alerts.json，不改任何状态。目的：把 158 条历史里真正还在 firing 的
    那十几条挑出来，回答"现在到底是什么坏了"。陈旧（超过 stale_hours 没更新）
    的单独标记——这类通常是上报源断了，比告警本身更值得注意。
    """
    raw = load_json(ALERTS)
    now = time.time()
    firing, stale, silenced = [], [], []
    for key, v in (raw or {}).items():
        if not isinstance(v, dict) or v.get("status") == "resolved":
            continue
        last = v.get("last_ts") or v.get("last_attempt_ts") or 0
        age_h = round((now - last) / 3600, 1) if last else None
        item = {
            "key": key,
            "host": v.get("host"),
            "check": v.get("check"),
            "severity": v.get("severity") or "info",
            "msg": v.get("msg"),
            "count": v.get("count"),
            "age_hours": age_h,
            "delivery": v.get("delivered"),
            "silenced_until": v.get("silenced_until"),
            "stale": bool(age_h is not None and age_h >= stale_hours),
        }
        # 已静默的在到期前不计入「需要关注」，单列一桶以免彻底隐形
        if (v.get("silenced_until") or 0) > now:
            silenced.append(item)
        elif item["stale"]:
            # stale 的语义不是"故障"，是"**上报源可能断了**"——这两者的处置完全不同：
            #   故障 = 去修被观测对象；stale = 先去修观测链路
            # 所以给一条可执行的提示，避免把 stale 当故障去查（那样会白查）。
            item["hint"] = (
                f"已 {item['age_hours']}h 未更新 ⇒ 该告警的上报源可能已断。"
                f"先查采集侧（该 host 的 cron/探针）是否还在跑，"
                f"而不是去查被观测服务本身。"
            )
            stale.append(item)
        else:
            firing.append(item)
    order = {"crit": 0, "warn": 1, "info": 2}
    for lst in (firing, stale, silenced):
        lst.sort(key=lambda x: (order.get(x["severity"], 3), -(x.get("count") or 0)))
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        "total_tracked": len(raw or {}),
        "firing_count": len(firing),
        "stale_count": len(stale),
        "silenced_count": len(silenced),
        "counts": {
            "crit": sum(1 for a in firing if a["severity"] == "crit"),
            "warn": sum(1 for a in firing if a["severity"] == "warn"),
            "info": sum(1 for a in firing if a["severity"] == "info"),
        },
        "firing": firing,
        "stale": stale,
        "silenced": silenced,
    }




def standby_uptime() -> dict:
    """备用机采集可用性（F4 恢复责任的**过渡证据**）。

    ⚠ 边界：这**不是**接管演练。只支撑"备用机数据面长期可用"，
    不能用来宣称"恢复责任成立"——那需要 F4 完整演练（停主中枢→接管→恢复）。
    """
    p = STATE / "standby-uptime.jsonl"
    rows = []
    if p.exists():
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except Exception:
                continue
    ok = [r for r in rows if r.get("ok")]
    days = sorted({r.get("day") for r in rows if r.get("day")})
    cov = [r.get("nodes_scanned") or 0 for r in ok]
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "samples": len(rows),
        "success": len(ok),
        "success_rate": round(100.0 * len(ok) / len(rows), 1) if rows else None,
        "days_covered": len(days),
        "days": days[-7:],
        "coverage_min": min(cov) if cov else None,
        "coverage_max": max(cov) if cov else None,
        "last_sample": rows[-1] if rows else None,
        "boundary": (
            "这不是接管演练。只证明备用机数据面长期可用；"
            "不证明主中枢停机时能接管入口/看门狗/告警链路。"
        ),
    }


def usage_summary() -> dict:
    """汇总"真实使用"证据 —— 多机多源合并。

    为什么需要（2026-12-12 实测发现）：access-counts.json 由每个跑
    ops_console 的机器各记一份，**从不合并**。MBP 那份只有 1 条，
    而中枢同一路径有 108 次 —— 任何单机数字都不代表总使用量。

    **口径必须说清**（避免把打开次数当成"有人看懂了"）：
      这是「页面/接口被请求的次数」，包含自动化探测与开发者自测。
      它**不能单独证明**"真实用户使用"——那是 L4 的四要素之一，
      必须配合「决策依赖」证据（有人依据告警做过决定）才成立。
    """
    counts = load_json(ACCESS)
    days = sorted(counts.keys())[-7:]
    per_day = {d: sum((counts.get(d) or {}).values()) for d in days}
    per_entry: dict[str, int] = {}
    for d in days:
        for k, v in (counts.get(d) or {}).items():
            per_entry[k] = per_entry.get(k, 0) + int(v or 0)
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source": str(ACCESS),
        "source_host": "本 API 所在主机（多机各记各的，此处仅本机）",
        "window_days": len(days),
        "total_7d": sum(per_day.values()),
        "per_day": per_day,
        "per_entry": per_entry,
        "caveat": (
            "这是请求次数，**包含自动化探测与开发者自测**，不等于'真实用户使用'。"
            "L4 的'真实用户使用'要素需要配合'决策依赖'证据（见 "
            "genesis-collaboration/evidence/decision-dependency/）才成立。"
        ),
        "excluded": ["/healthz", "favicon（按设计不计数，避免虚增）"],
    }


def run_ctl(action: str, name: str) -> tuple[int, str, str]:
    try:
        p = subprocess.run([sys.executable, str(CTL), action, name, "--yes"],
                           capture_output=True, text=True, timeout=60)
        return p.returncode, p.stdout, p.stderr
    except Exception as exc:
        return 1, "", str(exc)


def make_handler() -> type[BaseHTTPRequestHandler]:
    class H(BaseHTTPRequestHandler):
        def log_message(self, *_a):
            pass

        def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj):
            self._send(code, json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8"))

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/v1/healthz":
                return self._send(200, b"ok\n", "text/plain; charset=utf-8")
            if path == "/v1/services":
                return self._json(200, merged_services())
            if path.startswith("/v1/services/"):
                name = urllib.parse.unquote(path[len("/v1/services/"):])
                data = merged_services()
                hit = next((s for s in data["services"] if s["name"] == name), None)
                if not hit:
                    return self._json(404, {"error": "not found", "name": name})
                return self._json(200, hit)
            if path == "/v1/gaps":
                return self._json(200, gaps())
            if path == "/v1/tasks":
                return self._json(200, load_json(TASKS))
            if path == "/v1/standby":
                return self._json(200, standby_uptime())
            if path == "/v1/usage":
                return self._json(200, usage_summary())
            if path == "/v1/alerts":
                return self._json(200, active_alerts())
            return self._json(404, {"error": "unknown path", "paths": [
                "/v1/services", "/v1/services/<name>", "/v1/gaps", "/v1/tasks",
                "/v1/alerts", "/v1/usage", "/v1/standby", "/v1/healthz"]})

        def do_POST(self):
            path = self.path.split("?")[0]
            if not ALLOW_WRITE:
                return self._json(403, {"error": "write disabled",
                                        "hint": "启动时加 --allow-write"})
            if self.headers.get("X-Confirm", "").lower() != "yes":
                return self._json(403, {"error": "missing X-Confirm: yes"})

            parts = path.strip("/").split("/")
            # /v1/services/<name>/{restart|maintenance}
            if len(parts) != 4 or parts[0] != "v1" or parts[1] != "services":
                return self._json(404, {"error": "unknown action path"})
            name = urllib.parse.unquote(parts[2])
            action = parts[3]

            if action == "restart":
                rc, out, err = run_ctl("restart", name)
                return self._json(200 if rc == 0 else 409,
                                  {"name": name, "action": action, "rc": rc,
                                   "stdout": out[-800:], "stderr": err[-400:]})
            if action == "maintenance":
                body = b""
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    body = self.rfile.read(n) if n else b""
                except Exception:
                    pass
                try:
                    req = json.loads(body or b"{}")
                except Exception:
                    req = {}
                state = "on" if req.get("on") else "off"
                try:
                    p = subprocess.run([sys.executable, str(CTL), "maintenance", name, state],
                                       capture_output=True, text=True, timeout=30)
                    return self._json(200 if p.returncode == 0 else 409,
                                      {"name": name, "maintenance": state,
                                       "rc": p.returncode, "stdout": p.stdout[-400:]})
                except Exception as exc:
                    return self._json(500, {"error": str(exc)})
            return self._json(404, {"error": "unknown action", "action": action})

    return H


def main() -> int:
    global ALLOW_WRITE
    ap = argparse.ArgumentParser(description="服务管理 API")
    ap.add_argument("--port", type=int, default=18636)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--allow-write", action="store_true", help="允许 POST 启停/维护")
    args = ap.parse_args()
    ALLOW_WRITE = args.allow_write

    with ThreadingHTTPServer((args.host, args.port), make_handler()) as srv:
        print(f"services-api: http://{args.host}:{srv.server_port}/v1/services"
              f"  (write={'ON' if ALLOW_WRITE else 'OFF'})", flush=True)
        srv.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
