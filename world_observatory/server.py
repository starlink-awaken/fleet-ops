"""World Observatory V0.2 Strictly Read-Only Loopback Server (Track-B-AGY Round 2).

Security & Governance invariants:
- Loopback bind ONLY (127.0.0.1); refuses non-loopback host arguments.
- GET-only; POST/PUT/PATCH/DELETE/OPTIONS/HEAD return 405 Method Not Allowed.
- Host header validated strictly against 127.0.0.1:<port> / localhost:<port>, plus any
  explicitly configured `--allow-host` entries (e.g. Tailscale Serve MagicDNS name); 421 otherwise.
- Cache-Control: no-store, X-Content-Type-Options: nosniff, strict CSP.
- Exposes independent `/api/observatory/health` with PID, loaded version, and code SHA-256.
- Runs AGY-03 runtime/ABI preflight gate before serving.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import time
import urllib.parse
from collections.abc import Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from world_observatory import __version__
from world_observatory.collectors import (
    collect_full_snapshot,
    collect_view_a_overview,
    collect_view_b_topology,
    collect_view_c_command,
    collect_view_d_life,
    collect_view_e_knowledge,
    collect_view_f_value,
)
from world_observatory.fcrp import collect_fcrp_view
from world_observatory.knowledge_layer import clusters_kos_readonly, search_kos_readonly
from world_observatory.preflight import run_preflight
from world_observatory.provenance import iso_utc

CSP = "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
JSON_TYPE = "application/json; charset=utf-8"

# macOS/iCloud 云同步占位符标志: 文件内容未落地本地, 读取会阻塞。
SF_DATALESS = 0x40000000

STATIC_ASSETS = {
    "/": ("world.html", "text/html; charset=utf-8"),
    "/world.html": ("world.html", "text/html; charset=utf-8"),
    "/world.css": ("world.css", "text/css; charset=utf-8"),
    "/world.js": ("world.js", "text/javascript; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
    "/favicon.ico": ("favicon.svg", "image/svg+xml"),
}


def compute_loaded_code_sha256() -> str:
    pkg_dir = Path(__file__).resolve().parent
    h = hashlib.sha256()
    for p in sorted(pkg_dir.glob("*.py")):
        h.update(p.name.encode("utf-8"))
        h.update(b"\0")
        h.update(p.read_bytes())
        h.update(b"\n")
    return h.hexdigest()


def make_handler(
    genesis_root: Path,
    *,
    web_root: Path | None = None,
    enable_live_http: bool = True,
    kos_base_url: str = "http://127.0.0.1:8766",
    allowed_hosts: Sequence[str] | None = None,
):
    resolved_web = (web_root or (Path(__file__).resolve().parent / "web")).resolve(strict=True)
    resolved_genesis = genesis_root.resolve(strict=True)
    # Tailscale Serve 以 MagicDNS 名回写 Host 头(如 <host>.<tailnet>.ts.net:18634),
    # 故允许显式追加的受信 Host; 默认仍只认回环, 不放宽既有安全边界。
    extra_allowed_hosts = {h.strip() for h in (allowed_hosts or ()) if h.strip()}
    started_monotonic = time.monotonic()
    started_at_utc = iso_utc()
    code_sha256 = compute_loaded_code_sha256()

    class ObservatoryHandler(BaseHTTPRequestHandler):
        def _send_bytes(self, status: int, body: bytes = b"", media: str = "text/plain; charset=utf-8") -> None:
            self.send_response(status)
            self.send_header("Content-Type", media)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", CSP)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _send_json(self, status: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False).encode("utf-8")
            self._send_bytes(status, body, JSON_TYPE)

        def _host_allowed(self) -> bool:
            port = self.server.server_port
            allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
            allowed.update(extra_allowed_hosts)
            hosts = self.headers.get_all("Host")
            return bool(hosts) and len(hosts) == 1 and hosts[0] in allowed

        def do_GET(self) -> None:
            if not self._host_allowed():
                self._send_bytes(421, b"Misdirected Request\n")
                return

            parsed = urllib.parse.urlsplit(self.path)
            route = parsed.path

            if route in STATIC_ASSETS:
                if parsed.query:
                    self._send_bytes(404, b"Not Found\n")
                    return
                fname, media = STATIC_ASSETS[route]
                asset_path = resolved_web / fname
                try:
                    if asset_path.is_symlink() or not asset_path.is_file():
                        self._send_bytes(404, b"Not Found\n")
                        return
                    # 云同步占位文件(dataless)读取会阻塞 ⇒ 直接判不可用, 不挂起整个服务。
                    if getattr(asset_path.stat(), "st_flags", 0) & SF_DATALESS:
                        self._send_bytes(503, b"Asset not materialized locally\n")
                        return
                    self._send_bytes(200, asset_path.read_bytes(), media)
                except OSError:
                    self._send_bytes(404, b"Not Found\n")
                return

            if route == "/api/observatory/knowledge/search":
                qs = urllib.parse.parse_qs(parsed.query)
                q = (qs.get("q") or [""])[0]
                limit_raw = (qs.get("limit") or ["8"])[0]
                try:
                    limit = int(limit_raw)
                except ValueError:
                    limit = 8
                if not enable_live_http:
                    self._send_json(
                        200,
                        {
                            "state": "UNKNOWN",
                            "state_label": "未知",
                            "source": f"{kos_base_url}/api/v1/search",
                            "note": "Offline/test mode: live KOS query disabled",
                            "data": {"query_redacted": True, "count": 0, "redacted_count": 0, "results": []},
                        },
                    )
                    return
                self._send_json(200, search_kos_readonly(q, kos_base_url=kos_base_url, limit=limit))
                return

            if route == "/api/observatory/knowledge/clusters":
                qs = urllib.parse.parse_qs(parsed.query)
                q = (qs.get("q") or [""])[0]
                limit_raw = (qs.get("limit") or ["5"])[0]
                try:
                    limit = int(limit_raw)
                except ValueError:
                    limit = 5
                if not enable_live_http:
                    self._send_json(
                        200,
                        {
                            "state": "UNKNOWN",
                            "state_label": "未知",
                            "source": f"{kos_base_url}/api/v1/clusters",
                            "note": "Offline/test mode: live KOS clusters disabled",
                            "data": {"count": 0, "clusters": []},
                        },
                    )
                    return
                self._send_json(200, clusters_kos_readonly(q, kos_base_url=kos_base_url, limit=limit))
                return

            if parsed.query:
                self._send_bytes(404, b"Not Found\n")
                return

            if route == "/api/observatory/health":
                self._send_json(
                    200,
                    {
                        "status": "ok",
                        "read_only": True,
                        "bind_host": "127.0.0.1",
                        "port": self.server.server_port,
                        "pid": os.getpid(),
                        "version": __version__,
                        "code_sha256": code_sha256,
                        "started_at_utc": started_at_utc,
                        "uptime_s": round(time.monotonic() - started_monotonic, 3),
                        "observed_at": iso_utc(),
                        "live_http_enabled": enable_live_http,
                    },
                )
                return
            if route == "/api/observatory/summary":
                self._send_json(200, collect_view_a_overview(resolved_genesis, enable_live_http=enable_live_http))
                return
            if route == "/api/observatory/topology":
                self._send_json(200, collect_view_b_topology(resolved_genesis, enable_live_http=enable_live_http))
                return
            if route == "/api/observatory/command":
                self._send_json(200, collect_view_c_command(resolved_genesis))
                return
            if route == "/api/observatory/life":
                self._send_json(200, collect_view_d_life(resolved_genesis))
                return
            if route == "/api/observatory/knowledge":
                self._send_json(200, collect_view_e_knowledge(resolved_genesis, enable_live_http=enable_live_http))
                return
            if route == "/api/observatory/value":
                self._send_json(200, collect_view_f_value(resolved_genesis))
                return
            if route == "/api/observatory/full":
                self._send_json(200, collect_full_snapshot(resolved_genesis, enable_live_http=enable_live_http))
                return
            if route == "/api/observatory/fcrp":
                # FCRP 只读候选视图：仅消费已入库回执，不读生产配置、无网络
                self._send_json(200, collect_fcrp_view(resolved_genesis))
                return

            self._send_bytes(404, b"Not Found\n")

        def _reject_method(self) -> None:
            self._send_bytes(405, b"Method Not Allowed\n")

        do_HEAD = do_OPTIONS = do_POST = do_PUT = do_PATCH = do_DELETE = _reject_method

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

    return ObservatoryHandler


def main() -> int:
    parser = argparse.ArgumentParser(description="World Observatory V0.2 Strictly Read-Only Loopback Server")
    parser.add_argument(
        "--genesis-root",
        type=Path,
        default=Path(
            os.environ.get(
                "WORLD_OBSERVATORY_GENESIS_ROOT",
                str(Path.home() / "Documents/@WorldGenesis/world-genesis-v1.0"),
            )
        ),
        help="Path to world-genesis-v1.0 directory (or set WORLD_OBSERVATORY_GENESIS_ROOT)",
    )
    parser.add_argument("--port", type=int, default=18634, help="Loopback TCP port (default: 18634)")
    parser.add_argument("--offline", action="store_true", help="Disable live upstream HTTP probes")
    parser.add_argument(
        "--allow-host",
        action="append",
        default=[],
        metavar="HOST[:PORT]",
        help="额外允许的 Host 头(可重复)。用于 Tailscale Serve 以 MagicDNS 名回写 Host 的发布面; 默认仍只认回环。",
    )
    parser.add_argument("--skip-preflight", action="store_true", help="Skip preflight gate (testing only)")
    args = parser.parse_args()

    if not args.skip_preflight:
        pre = run_preflight(bind_port=args.port if args.port > 0 else None)
        if not pre.passed:
            print(f"[PREFLIGHT REJECTED] {'; '.join(pre.reasons)}", flush=True)
            return 2

    handler = make_handler(
        args.genesis_root,
        enable_live_http=not args.offline,
        allowed_hosts=args.allow_host,
    )
    with ThreadingHTTPServer(("127.0.0.1", args.port), handler) as server:
        print(
            f"World Observatory {__version__} (strictly read-only) http://127.0.0.1:{server.server_port}/world.html",
            flush=True,
        )
        server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
