"""alert_gateway — 告警双路由网关（部署 unit-net-01，标准库 only）。

POST /alert   接收 alert/1 或 Alertmanager webhook 格式，归一化后入内存环形 + 追加 jsonl
GET  /alerts  Agent 投影：机读拉取（?limit=N&since=ISO）
GET  /healthz 存活
GET  /metrics obs_gateway_* 指标
可选 Bearer 鉴权（OBS_GATEWAY_TOKEN 环境变量；建议 nginx 层再加一道）。

宪法红线：告警非授权——归一化输出永远携带 authorization_disclaimer。
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

DISCLAIMER = ("alert is fact + suggested check path only; receiving an alert "
              "is NOT authorization to act; response follows the decision chain")
RING = 1000


def normalize(raw: dict) -> dict:
    """alert/1 直通；Alertmanager webhook（{alerts:[...]}）逐条转 alert/1。"""
    if "alerts" in raw and isinstance(raw["alerts"], list):
        out = []
        for a in raw["alerts"]:
            out.append({
                "schema": "alert/1",
                "alert_id": a.get("fingerprint") or a.get("labels", {}).get("alertname", "am"),
                "severity": a.get("labels", {}).get("severity", "warning"),
                "source": "alertmanager",
                "summary": a.get("annotations", {}).get("summary", ""),
                "facts": {"labels": a.get("labels", {}), "status": a.get("status")},
                "suggest_check": a.get("annotations", {}).get("runbook_url", ""),
                "authorization_disclaimer": DISCLAIMER,
                "created_at": a.get("startsAt", dt.datetime.now(dt.UTC).isoformat()),
            })
        return {"kind": "batch", "alerts": out}
    doc = dict(raw)
    doc.setdefault("schema", "alert/1")
    doc.setdefault("severity", "warning")
    doc.setdefault("authorization_disclaimer", DISCLAIMER)
    doc.setdefault("created_at", dt.datetime.now(dt.UTC).isoformat())
    return {"kind": "single", "alerts": [doc]}


def validate_alert_payload(raw) -> str | None:
    """POST /alert 入口校验；通过返回 None，拒收返回原因（agora/MCP 污染防御）。

    - jsonrpc 载荷（MCP 握手/tools-list 等）一律拒收：svc:alerts 不是 MCP 端点；
    - 非 JSON object 拒收（防 normalize 对 list/str 抛 ValueError）；
    - 单条格式（非 alerts 批量）缺 source 或 summary 拒收——告警必须可归因、可读。
    """
    if not isinstance(raw, dict):
        return "payload must be a JSON object"
    if "jsonrpc" in raw:
        return "jsonrpc payload rejected (MCP/agora misroute; svc:alerts is not an MCP endpoint)"
    if "alerts" not in raw and ("source" not in raw or "summary" not in raw):
        return "missing required fields: source, summary"
    return None


DEFAULT_MAX_LOG_BYTES = 20 * 1024 * 1024


def default_log_file() -> str:
    env_path = os.environ.get("OBS_GATEWAY_LOG_FILE")
    if env_path:
        return env_path
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "alerts.jsonl")


class Store:
    """内存环形 + jsonl 追加持久化；重启回填最近 RING 条并延续计数；写加锁、超限单代轮转。"""

    def __init__(self, log_file: str | None, max_bytes: int | None = None):
        self.deque: collections.deque = collections.deque(maxlen=RING)
        self.total = 0
        self.started = time.time()
        self.log_file = log_file or None
        self.max_bytes = max_bytes if max_bytes is not None else int(
            os.environ.get("OBS_GATEWAY_LOG_MAX_BYTES", str(DEFAULT_MAX_LOG_BYTES)))
        self._lock = threading.Lock()
        self._load_existing()

    def _load_existing(self) -> None:
        if not self.log_file or not os.path.exists(self.log_file):
            return
        try:
            with open(self.log_file, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        item = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(item, dict):
                        self.deque.append(item)
                        self.total += 1
        except OSError as exc:
            print(f"[gateway] load existing log failed: {type(exc).__name__}", file=sys.stderr)

    def _rotate_if_needed(self) -> None:
        try:
            if os.path.getsize(self.log_file) > self.max_bytes:
                os.replace(self.log_file, self.log_file + ".1")
        except OSError as exc:
            print(f"[gateway] rotate log failed: {type(exc).__name__}", file=sys.stderr)

    def add(self, alerts: list[dict]) -> None:
        if not alerts:
            return
        with self._lock:
            for a in alerts:
                self.deque.append(a)
                self.total += 1
            if self.log_file:
                try:
                    lines = "".join(json.dumps(a, ensure_ascii=False) + "\n" for a in alerts)
                    with open(self.log_file, "a", encoding="utf-8") as fh:
                        fh.write(lines)
                    self._rotate_if_needed()
                except OSError as exc:
                    print(f"[gateway] append log failed: {type(exc).__name__}", file=sys.stderr)

    def list_alerts(self, limit: int = 50, since: str | None = None) -> tuple[int, list[dict]]:
        with self._lock:
            total = self.total
            items = list(self.deque)
        if since:
            items = [a for a in items if str(a.get("created_at", "")) > since]
        return total, items[-limit:] if limit >= 0 else []

    def stats(self) -> int:
        with self._lock:
            return self.total


def build_handler(store: Store, token: str | None, on_alert=None):
    """构建请求处理器。on_alert(alerts) 为可选的人通道推送回调（best-effort，由 push 模块注入）。"""
    class Handler(BaseHTTPRequestHandler):
        def _auth(self) -> bool:
            if not token:
                return True
            header = self.headers.get("Authorization", "")
            return header == f"Bearer {token}"

        def _json(self, code: int, obj) -> None:
            body = json.dumps(obj, ensure_ascii=False, indent=2).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urlparse(self.path)
            if u.path == "/healthz":
                self._json(200, {"gateway": "up", "alerts_total": store.stats()})
            elif u.path == "/alerts":
                if not self._auth():
                    self._json(401, {"error": "token required"})
                    return
                q = parse_qs(u.query)
                limit = int(q.get("limit", ["50"])[0])
                since = q.get("since", [None])[0]
                total, items = store.list_alerts(limit, since)
                self._json(200, {"schema": "alerts/1", "total": total,
                                 "alerts": items, "authorization_disclaimer": DISCLAIMER})
            elif u.path == "/metrics":
                lines = [
                    "# HELP obs_gateway_alerts_total alerts accepted",
                    "# TYPE obs_gateway_alerts_total counter",
                    f"obs_gateway_alerts_total {store.stats()}",
                    "# HELP obs_gateway_uptime_seconds gateway uptime",
                    "# TYPE obs_gateway_uptime_seconds gauge",
                    f"obs_gateway_uptime_seconds {round(time.time() - store.started, 1)}",
                ]
                body = ("\n".join(lines) + "\n").encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; version=0.0.4")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_error(404)

        def do_POST(self):
            if urlparse(self.path).path != "/alert":
                self.send_error(404)
                return
            if not self._auth():
                self._json(401, {"error": "token required"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            try:
                raw = json.loads(self.rfile.read(length) or b"{}")
            except json.JSONDecodeError:
                self._json(400, {"error": "invalid json"})
                return
            reject = validate_alert_payload(raw)
            if reject:
                print(f"[gateway] reject: {reject}", file=sys.stderr)
                self._json(400, {"error": reject})
                return
            norm = normalize(raw)
            store.add(norm["alerts"])
            if on_alert:
                try:
                    on_alert(norm["alerts"])  # 人通道推送，best-effort，失败不影响收货
                except Exception as e:  # noqa: BLE001 —— best-effort：推送异常绝不阻断收货
                    print(f"[gateway] on_alert dispatch failed: {type(e).__name__}",
                          file=sys.stderr)
            self._json(200, {"accepted": len(norm["alerts"])})

        def log_message(self, format, *args):
            del format, args

    return Handler


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=9210)
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--log-file", default=None,
                    help="append alerts jsonl here (default: OBS_GATEWAY_LOG_FILE or alerts.jsonl next to script)")
    args = ap.parse_args(argv)
    if args.log_file is None:
        args.log_file = default_log_file()
    return args


def main() -> int:
    args = parse_args()
    token = os.environ.get("OBS_GATEWAY_TOKEN") or None
    store = Store(args.log_file)

    # 人通道推送（A1b-3）：默认关闭。
    # - OBS_PUSH_URL 路径：OBS_PUSH_ENABLED=1 且 OBS_PUSH_URL 非空时启用。
    # - ntfy 路径（Q3-A）：NTFY_SERVER 与 NTFY_TOPIC 均非空时启用（守窗人通道）。
    # - Telegram 路径（备援）：TG_BOT_TOKEN 与 TG_CHAT_ID 均非空时启用。
    # 转发在 daemon 线程异步执行：POST /alert 立即返回，不被外发端点拖住；
    # 端点/凭证值不写入日志；推送失败 best-effort 降级，不影响收货。
    on_alert = None
    try:
        from push import (
            is_enabled,
            ntfy_enabled,
            ntfy_many,
            push_many,
            telegram_enabled,
            telegram_many,
        )

        def _forward(alerts: list[dict]) -> None:
            def run() -> None:
                push_many(alerts)      # OBS_PUSH_URL 通用路径（未启用时内部跳过）
                ntfy_many(alerts)      # ntfy 守窗人通道（未配置时内部跳过）
                telegram_many(alerts)  # Telegram 备援（未配置时内部跳过）

            threading.Thread(target=run, daemon=True).start()

        if is_enabled() or ntfy_enabled() or telegram_enabled():
            on_alert = _forward
    except Exception:  # noqa: BLE001 —— push 模块缺失/损坏时降级为无推送网关，不崩
        on_alert = None

    ThreadingHTTPServer((args.bind, args.port), build_handler(store, token, on_alert)).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
