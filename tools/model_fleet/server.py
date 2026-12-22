#!/usr/bin/env python3
"""model-fleet 控制面 HTTP 服务（只读 API）。

端点：
  /health          -> 健康状态
  /inventory       -> SSOT 清单摘要
  /status          -> 各节点 LM Studio 状态
  /verify?node=X   -> 按 SSOT 校验某机模型
  /gaps            -> 只读对账：SSOT 冷备/温备缺口
默认绑定 127.0.0.1:18690（tailscale serve/ssh -R 代理到 VIP）。
"""
from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import fleet


class Handler(BaseHTTPRequestHandler):
    def _json(self, code: int, obj) -> None:
        body = json.dumps(obj, ensure_ascii=False, indent=1).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        u = urlparse(self.path)
        path = u.path
        q = parse_qs(u.query)
        try:
            if path == "/health":
                models = fleet.parse_inventory(__import__("pathlib").Path(fleet.DEFAULT_INVENTORY))
                self._json(200, {"status": "ok", "ssot_models": len(models)})
            elif path == "/inventory":
                models = fleet.parse_inventory(__import__("pathlib").Path(fleet.DEFAULT_INVENTORY))
                self._json(200, {"count": len(models),
                                 "models": [{"path": m["path"], "bytes": m["bytes"],
                                             "hosts": m.get("hosts", [])} for m in models]})
            elif path == "/status":
                # 复用 status 逻辑的输出（简化：直接调用各节点探测）
                out: dict[str, dict] = {}
                for name, target in fleet.NODES.items():
                    probe = (
                        "echo -n V=$(~/.lmstudio/bin/lms --version 2>/dev/null|head -1);"
                        "echo -n M=$(find -L ~/.lmstudio/models -mindepth 2 -maxdepth 2 -type d 2>/dev/null|wc -l|tr -d ' ')"
                    )
                    rc, so, _ = fleet.run(fleet.ssh_cmd(target, "bash -lc '" + probe + "'"), timeout=40)
                    out[name] = {"ver": so.split("V=")[-1].split("M=")[0] if "V=" in so else "?",
                                 "models": so.split("M=")[-1] if "M=" in so else "?"}
                self._json(200, out)
            elif path == "/verify":
                node = q.get("node", [None])[0]
                if not node:
                    self._json(400, {"error": "missing node"})
                    return
                models = fleet.parse_inventory(__import__("pathlib").Path(fleet.DEFAULT_INVENTORY))
                target = fleet.NODES.get(node, node)
                ok = mismatch = missing = 0
                for m in models:
                    if node not in m.get("hosts", []):
                        continue
                    b, n = fleet._remote_model_stat(target, m["path"])
                    if b == 0 and n == 0:
                        missing += 1
                    elif b == m["bytes"] and n == m["files"]:
                        ok += 1
                    else:
                        mismatch += 1
                self._json(200, {"node": node, "ok": ok, "mismatch": mismatch, "missing": missing})
            elif path == "/gaps":
                models = fleet.parse_inventory(__import__("pathlib").Path(fleet.DEFAULT_INVENTORY))
                missing_cold = []
                missing_warm = []
                missing_primary = []
                no_hosts = []
                for m in models:
                    hosts = [h.strip() for h in m.get("hosts", []) if h and str(h).strip()]
                    mp = m.get("path", "?")
                    if not hosts:
                        no_hosts.append(mp)
                    if "unit-nas-01" not in hosts:
                        missing_cold.append({"path": mp, "hosts": hosts, "bytes": m.get("bytes", 0)})
                    if "unit-mac-02" not in hosts:
                        missing_warm.append({"path": mp, "hosts": hosts, "bytes": m.get("bytes", 0)})
                    if not m.get("primary"):
                        missing_primary.append(mp)
                self._json(200, {
                    "total": len(models),
                    "missing_cold_unit_nas_01": missing_cold,
                    "missing_warm_unit_mac_02": missing_warm,
                    "missing_primary": missing_primary,
                    "no_hosts": no_hosts,
                })
            else:
                self._json(404, {"error": "not found"})
        except Exception as e:  # noqa: BLE001
            self._json(500, {"error": str(e)})

    def log_message(self, fmt, *args) -> None:  # noqa: A003
        pass


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=18690)
    a = p.parse_args()
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    print(f"model-fleet API on http://{a.host}:{a.port}", flush=True)
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
