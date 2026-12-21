#!/usr/bin/env python3
"""网关只读就绪自检（跑在 unit-net-01，端口 18640）。

## 为什么需要它

网关加了 basic auth 后，**独立复核方没有密码就无法验证任何业务路由**
（实测复核包有 7 项只能标 UNK）。

但"能不能访问"和"后端活着吗"是两件事。本服务只回答后者：
从网关宿主探测各后端，返回**只读的**可达性矩阵。

## 安全边界（重要）

- 只返回 **http 状态码 + 是否可达**，不返回任何后端响应体
- 不暴露路由清单以外的信息
- 监听 `127.0.0.1`（网关经 nginx 反代，不直接对外）
- 无写操作、无凭据、无业务数据

⇒ 因此网关对它 `auth_basic off` 是安全的。

## 用法
    python3 gateway_readiness.py --port 18640
    curl -s http://127.0.0.1:18640/readiness | python3 -m json.tool
"""
from __future__ import annotations

import argparse
import json
import subprocess
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# 后端探测表：(名称, 后端地址, 路径, Host 头或 None)
# Host 头是 tailscale serve 的路由依据（不带会 404）
#
# ⚠ 2026-12-21 订正：原值指向 unit-mac-03 (100.93.88.38) —— 那台的六旧实例
#   2026-12-18 已退役 ⇒ 每个探针都要等满 5s 超时 ⇒ 5 个探针串起来 >25s
#   ⇒ 独立复核方的 /readiness 必然超时（实测 curl 000）⇒ 复核通道等于断的。
#   ⇒ 改指 unit-ops-01 (100.111.221.105)（de-mac 迁移后唯一在役中枢），
#     Host 用其 node 级 serve 注册名（serve 按 Host 路由）。
#   ⚠ 后端清单的**唯一真源**是 tools/gateway_failover.py 的 BACKENDS 表
#     （同一份清单也驱动 upstream 渲染与 ops_selfcheck 的网关侧探测）。
TARGETS = [
    ("hawkui", "http://100.111.221.105:3000/api/overview", "unit-ops-01.starling-lungfish.ts.net"),
    ("world-observatory", "http://100.111.221.105:18633/world.html", "unit-ops-01.starling-lungfish.ts.net"),
    ("ops-console", "http://100.111.221.105:18634/healthz", "unit-ops-01.starling-lungfish.ts.net"),
    ("services-api", "http://100.111.221.105:18636/v1/healthz", "unit-ops-01.starling-lungfish.ts.net"),
    ("fleet-hub", "http://100.111.221.105:18637/healthz", "unit-ops-01.starling-lungfish.ts.net"),
]
TIMEOUT_S = 5


def probe(url: str, host: str | None) -> tuple[str, int]:
    cmd = ["curl", "-s", "--max-time", str(TIMEOUT_S), "-o", "/dev/null",
           "-w", "%{http_code}"]
    if host:
        cmd += ["-H", f"Host: {host}"]
    cmd.append(url)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_S + 3)
        code = (p.stdout or "").strip()
        if code.isdigit():
            return code, int(code)
        return "ERR", 0
    except Exception:
        return "ERR", 0


def build() -> dict:
    rows = []
    for name, url, host in TARGETS:
        code, num = probe(url, host)
        # 200 = 正常；401/403 = 活着但要认证（也算可达）；其他 = 异常
        alive = num in (200, 401, 403)
        rows.append({"name": name, "code": code, "alive": alive})
    bad = [r["name"] for r in rows if not r["alive"]]
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "node": "unit-net-01",
        "backends_total": len(rows),
        "backends_alive": sum(1 for r in rows if r["alive"]),
        "backends": rows,
        "verdict": "OK" if not bad else "DEGRADED",
        "note": (
            "只读自检：仅返回后端 http 状态码与可达性，不含任何业务数据。"
            "200=正常；401/403=活着但要认证（同样算可达）。"
            "本端点无需网关凭据，供独立复核方核验后端存活。"
        ),
    }


class H(BaseHTTPRequestHandler):
    def log_message(self, *_a):
        pass

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/readiness":
            body = json.dumps(build(), ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/healthz":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"ok\n")
            return
        self.send_response(404)
        self.end_headers()


def main() -> int:
    ap = argparse.ArgumentParser(description="网关只读就绪自检")
    ap.add_argument("--port", type=int, default=18640)
    ap.add_argument("--host", default="127.0.0.1")
    args = ap.parse_args()
    with ThreadingHTTPServer((args.host, args.port), H) as srv:
        print(f"gateway-readiness: http://{args.host}:{srv.server_port}/readiness", flush=True)
        srv.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
