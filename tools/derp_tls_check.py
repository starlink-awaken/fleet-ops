#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""DERP 中继 TLS/SNI 与证书有效期拨测。

  derp_tls_check.py [--notify] [--json] [--timeout SEC]

弥补 probes.d/derp_tcp.sh 只做 TCP 8443 建连的盲区: 直接使用域名 SNI 发起真实
TLS 握手并核验证书有效期, 捕获中间盒 SNI 级 TCP RST 阻断与证书临期问题。
结果原子写入 <state>/derp_tls.json; 加 --notify 时接入 fleet-ops 统一告警通道。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import socket
import ssl
import sys
import time
from pathlib import Path
from typing import Callable

import notify
from fleetlib import state_dir as default_state_dir

DERP_ENDPOINTS: tuple[dict[str, object], ...] = (
    {
        "host_id": "bd-bj",
        "label": "derp-bj2",
        "hostname": "120.48.23.127",
        "port": 8443,
        "region_id": 901,
        "cert_sha256": "1b06763939ae1115429bca7f1eb55cf1a7c9c962dea37e4fb6ef78805b4d7593",
    },
    {"host_id": "tencent-sh", "label": "derp-sh", "hostname": "derp.fshwjw.top", "port": 8443, "region_id": 900},
)


def probe_endpoint(
    host: str,
    port: int = 8443,
    timeout: float = 5.0,
    *,
    cert_sha256: str | None = None,
) -> dict[str, object]:
    """发起真实 TLS 握手并核验证书有效期或 SHA-256 指纹钉扎。"""
    t0 = time.monotonic()
    try:
        if cert_sha256:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            with socket.create_connection((host, port), timeout=timeout) as sock:
                with ctx.wrap_socket(sock, server_hostname=None) as ssock:
                    latency_ms = round((time.monotonic() - t0) * 1000, 1)
                    der = ssock.getpeercert(binary_form=True)
                    actual = hashlib.sha256(der).hexdigest() if der else ""
                    if actual != cert_sha256.lower():
                        return {
                            "ok": False,
                            "latency_ms": latency_ms,
                            "cert_days_left": None,
                            "error": f"CertPinMismatch: got {actual[:16]}",
                        }
                    return {
                        "ok": True,
                        "latency_ms": latency_ms,
                        "cert_days_left": None,
                        "error": None,
                    }
        ctx = ssl.create_default_context()
        with socket.create_connection((host, port), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as ssock:
                latency_ms = round((time.monotonic() - t0) * 1000, 1)
                cert = ssock.getpeercert() or {}
                not_after = cert.get("notAfter")
                cert_days_left = (
                    round((ssl.cert_time_to_seconds(not_after) - time.time()) / 86400, 1)
                    if not_after
                    else None
                )
                return {
                    "ok": True,
                    "latency_ms": latency_ms,
                    "cert_days_left": cert_days_left,
                    "error": None,
                }
    except (OSError, ssl.SSLError, ValueError) as exc:
        latency_ms = round((time.monotonic() - t0) * 1000, 1)
        return {
            "ok": False,
            "latency_ms": latency_ms,
            "cert_days_left": None,
            "error": f"{type(exc).__name__}: {exc}",
        }


def run(
    *,
    notify_on: bool = False,
    probe_fn: Callable[..., dict[str, object]] = probe_endpoint,
    state_dir: Path | None = None,
    cert_warn_days: float = 14.0,
    timeout: float = 5.0,
) -> dict[str, object]:
    """执行全部 DERP 节点的 TLS/SNI 拨测, 落盘状态并按需触发或恢复告警。"""
    results: list[dict[str, object]] = []
    for ep in DERP_ENDPOINTS:
        pin = ep.get("cert_sha256")
        if probe_fn is probe_endpoint and pin:
            reading = probe_fn(str(ep["hostname"]), int(ep["port"]), timeout, cert_sha256=str(pin))
        else:
            reading = probe_fn(str(ep["hostname"]), int(ep["port"]), timeout)
        results.append({**ep, **reading})

    total = len(results)
    ok_count = sum(1 for item in results if item["ok"])
    failed_count = total - ok_count
    out: dict[str, object] = {
        "ts": time.time(),
        "ok_count": ok_count,
        "failed_count": failed_count,
        "total": total,
        "endpoints": results,
    }

    target_dir = state_dir if state_dir is not None else default_state_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    tmp = target_dir / "derp_tls.tmp"
    tmp.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target_dir / "derp_tls.json")

    if notify_on:
        fail_sev = "crit" if failed_count >= 2 else "warn"
        for item in results:
            hid = str(item["host_id"])
            label = str(item["label"])
            hostname = str(item["hostname"])
            port = int(item["port"])
            if not item["ok"]:
                notify.send(
                    hid,
                    "derp-tls",
                    fail_sev,
                    f"{label} ({hostname}:{port}) TLS/SNI 握手失败: {item['error']} (当前可用 DERP {ok_count}/{total})",
                )
            else:
                notify.resolve(hid, "derp-tls")
                days = item.get("cert_days_left")
                if days is not None and float(days) < cert_warn_days:
                    notify.send(
                        hid,
                        "derp-cert",
                        "warn",
                        f"{label} ({hostname}) 证书将在 {float(days):.1f} 天后过期",
                    )
                else:
                    notify.resolve(hid, "derp-cert")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--notify", action="store_true", help="将失败/恢复结果同步到 fleet-ops 告警引擎")
    ap.add_argument("--json", action="store_true", help="输出 JSON 格式结果")
    ap.add_argument("--timeout", type=float, default=5.0, help="单端点 TLS 握手超时秒数(默认 5.0)")
    args = ap.parse_args()

    out = run(notify_on=args.notify, timeout=args.timeout)
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(f"DERP TLS/SNI 拨测完成: 可用 {out['ok_count']}/{out['total']}")
        for item in out["endpoints"]:  # type: ignore[union-attr]
            if item["ok"]:
                days = item["cert_days_left"]
                cert_desc = f"证书余 {days} 天" if days is not None else "证书余期未知"
                print(f"[OK] {item['label']} ({item['hostname']}:{item['port']}) {item['latency_ms']}ms {cert_desc}")
            else:
                print(f"[FAIL] {item['label']} ({item['hostname']}:{item['port']}) {item['latency_ms']}ms {item['error']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
