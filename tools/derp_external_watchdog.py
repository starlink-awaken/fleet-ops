#!/usr/bin/env python3
"""从独立公网故障域探测 DERP 端点并在异常时告警。

该脚本只依赖 Python 标准库，适合部署到公网 VPS 的 cron。它同时验证
HTTPS 状态、证书 SHA-256 指纹和 Tailscale 风格 STUN 响应，避免把「端口开着」
误判成 DERP 可用。状态文件只记录失败次数和上次告警时间，推送 URL 不入仓。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import socket
import ssl
import struct
import sys
import time
import urllib.parse
import urllib.error
import urllib.request
import zlib
from pathlib import Path


DEFAULT_HOST = "82.156.154.76"
DEFAULT_PORT = 8443
DEFAULT_STUN_PORT = 3478
DEFAULT_CERT_SHA256 = (
    "f7ce816cf223569a904a9874c2c7a995106e00efd14ca7a991447106e43faa05"
)
DEFAULT_STATE = "/var/lib/fleet-ops/derp-external-watchdog.json"
DEFAULT_PUSH_URL = "/root/.fleet-ops/push-url"
ALERT_REPEAT_SECONDS = 3600


def _stun_packet() -> bytes:
    txid = os.urandom(12)
    software = b"tailnode"
    attrs = struct.pack("!HH", 0x8022, len(software)) + software
    length = len(attrs) + 8
    header = struct.pack("!HHI", 0x0001, length, 0x2112A442) + txid
    fingerprint = (zlib.crc32(header + attrs) & 0xFFFFFFFF) ^ 0x5354554E
    return header + attrs + struct.pack("!HHI", 0x8028, 4, fingerprint)


def probe_stun(host: str, port: int, timeout: float) -> tuple[bool, str]:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(timeout)
            sock.sendto(_stun_packet(), (host, port))
            response, _ = sock.recvfrom(2048)
        if response[:2] != b"\x01\x01":
            return False, "unexpected STUN response"
        return True, "ok"
    except (OSError, ValueError) as exc:
        return False, f"{type(exc).__name__}: {exc}"


def probe_https(
    host: str,
    port: int,
    cert_sha256: str,
    timeout: float,
    path: str = "/derp/probe",
) -> tuple[bool, str]:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((host, port), timeout=timeout) as raw:
            with context.wrap_socket(raw, server_hostname=host) as conn:
                actual = hashlib.sha256(conn.getpeercert(binary_form=True)).hexdigest()
                if actual.lower() != cert_sha256.lower().removeprefix("sha256-raw:"):
                    return False, f"certificate fingerprint mismatch: {actual}"
                request = (
                    f"GET {path} HTTP/1.1\r\nHost: {host}\r\n"
                    "Connection: close\r\nUser-Agent: fleet-derp-watchdog/1\r\n\r\n"
                ).encode("ascii")
                conn.sendall(request)
                response = b""
                while b"\r\n\r\n" not in response and len(response) < 65536:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    response += chunk
        first = response.split(b"\r\n", 1)[0].decode("ascii", "replace")
        parts = first.split()
        if len(parts) < 2 or not parts[1].isdigit():
            return False, f"invalid HTTP response: {first[:120]}"
        status = int(parts[1])
        if status != 200:
            return False, f"HTTP status {status}"
        return True, f"HTTP {status}; cert {actual[:16]}"
    except (OSError, ssl.SSLError, ValueError) as exc:
        return False, f"{type(exc).__name__}: {exc}"


def probe_once(host: str, port: int, stun_port: int, cert_sha256: str, timeout: float) -> dict:
    https_ok, https_detail = probe_https(host, port, cert_sha256, timeout)
    stun_ok, stun_detail = probe_stun(host, stun_port, timeout)
    return {
        "host": host,
        "port": port,
        "stun_port": stun_port,
        "https": {"ok": https_ok, "detail": https_detail},
        "stun": {"ok": stun_ok, "detail": stun_detail},
        "ok": https_ok and stun_ok,
        "observed_at": int(time.time()),
    }


def _read_state(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def _push(push_url_path: Path, message: str) -> None:
    url = push_url_path.read_text(encoding="utf-8").strip()
    if not url:
        raise RuntimeError("push URL is empty")
    if "{msg}" in url:
        encoded = urllib.parse.quote(message, safe="")
        target = url.replace("{msg}", encoded)
        with urllib.request.urlopen(target, timeout=15) as response:
            if response.status >= 400:
                raise RuntimeError(f"push HTTP {response.status}")
        return
    request = urllib.request.Request(
        url,
        data=message.encode("utf-8"),
        method="POST",
        headers={"Title": "fleet-derp-watchdog", "Priority": "high", "Tags": "rotating_light"},
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        if response.status >= 400:
            raise RuntimeError(f"push HTTP {response.status}")


def _message(result: dict) -> str:
    return (
        f"[CRIT] DERP 906 外部探测失败 https={result['https']['detail']} "
        f"stun={result['stun']['detail']}"
    )


def _safe_push_error(exc: Exception) -> str:
    """返回不含推送地址和查询参数的稳定错误摘要。"""
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTPError status={exc.code}"
    if isinstance(exc, urllib.error.URLError):
        return "URLError"
    if isinstance(exc, OSError):
        errno = getattr(exc, "errno", None)
        return f"{type(exc).__name__} errno={errno}" if errno is not None else type(exc).__name__
    if isinstance(exc, UnicodeError):
        return "UnicodeError: invalid push URL encoding"
    if isinstance(exc, RuntimeError):
        text = str(exc)
        if text == "push URL is empty":
            return "RuntimeError: push URL is empty"
        if text.startswith("push HTTP ") and text[10:].isdigit():
            return f"RuntimeError: push HTTP {text[10:]}"
        return "RuntimeError: push failed"
    return "push failed"


def _try_push(state: dict, push_url_path: Path, message: str, kind: str, now: int) -> bool:
    """尽力发送告警，并把发送结果写入状态。

    告警通道属于辅助面，不能阻止探测结果落盘。URLError/HTTPError
    均继承 OSError，因此不在异常元组里重复列出。调用方随后仍会写状态
    文件，并通过返回值决定退出码。
    """
    try:
        _push(push_url_path, message)
    except (OSError, RuntimeError, UnicodeError) as exc:
        error = _safe_push_error(exc)
        state["last_push_error"] = error
        state["last_push_at"] = now
        state["last_push_kind"] = kind
        print(f"{kind}告警推送失败: {error}", file=sys.stderr)
        return False
    state["last_push_error"] = None
    state["last_push_at"] = now
    state["last_push_kind"] = kind
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--stun-port", type=int, default=DEFAULT_STUN_PORT)
    parser.add_argument("--cert-sha256", default=DEFAULT_CERT_SHA256)
    parser.add_argument("--timeout", type=float, default=8.0)
    parser.add_argument("--state", default=DEFAULT_STATE)
    parser.add_argument("--push-url", default=DEFAULT_PUSH_URL)
    parser.add_argument("--dry-run", action="store_true", help="不写状态、不发送告警")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    result = probe_once(args.host, args.port, args.stun_port, args.cert_sha256, args.timeout)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    else:
        print(
            f"DERP 906 https={'OK' if result['https']['ok'] else 'FAIL'} "
            f"stun={'OK' if result['stun']['ok'] else 'FAIL'}"
        )
        if not result["ok"]:
            print(_message(result), file=sys.stderr)

    if args.dry_run:
        return 0 if result["ok"] else 1

    state_path = Path(args.state)
    state = _read_state(state_path)
    now = int(time.time())
    was_failed = bool(state.get("failed"))
    recovery_pending = bool(state.get("recovery_alert_pending"))
    state.update({"failed": not result["ok"], "last_result": result})
    push_failed = False
    if result["ok"]:
        if was_failed or recovery_pending:
            push_failed = not _try_push(
                state,
                Path(args.push_url),
                "[恢复] DERP 906 外部探测恢复",
                "恢复",
                now,
            )
            state["recovery_alert_pending"] = push_failed
        else:
            state["recovery_alert_pending"] = False
        state["last_alert"] = None
    else:
        state["recovery_alert_pending"] = False
        last_alert = int(state.get("last_alert") or 0)
        if now - last_alert >= ALERT_REPEAT_SECONDS:
            push_failed = not _try_push(
                state,
                Path(args.push_url),
                _message(result),
                "失败",
                now,
            )
            if not push_failed:
                state["last_alert"] = now
    _write_state(state_path, state)
    if push_failed:
        return 2
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
