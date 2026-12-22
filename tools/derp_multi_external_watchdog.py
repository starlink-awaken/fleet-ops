#!/usr/bin/env python3
"""从配置驱动的独立观察点检查全部在册 DERP Region。

该工具只读 ``config/derp_map.toml``，逐个核验 HTTPS、证书形态和 STUN。
它不修改控制面、不切换 Region，也不负责安装调度。状态文件按 Region 保存，
告警通道失败时仍然先落盘观测结果。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import socket
import ssl
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError as exc:  # pragma: no cover - interpreter contract
    raise SystemExit("需要 Python 3.11+，请使用仓库规定的 Python 3.13 入口") from exc


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "config" / "derp_map.toml"
DEFAULT_STATE = "/var/lib/fleet-ops/derp-multi-external-watchdog.json"
DEFAULT_PUSH_URL = "/root/.fleet-ops/push-url"
DEFAULT_STUN_PORT = 3478
ALERT_REPEAT_SECONDS = 3600


class ConfigError(ValueError):
    """DERP 期望值配置不可判。"""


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
    cert_sha256: str | None,
    timeout: float,
    path: str = "/derp/probe",
) -> tuple[bool, str]:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    if cert_sha256:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    else:
        context.load_default_certs()
        context.check_hostname = True
        context.verify_mode = ssl.CERT_REQUIRED
    try:
        with socket.create_connection((host, port), timeout=timeout) as raw:
            with context.wrap_socket(raw, server_hostname=host) as conn:
                if cert_sha256:
                    actual = hashlib.sha256(conn.getpeercert(binary_form=True)).hexdigest()
                    expected = cert_sha256.lower().removeprefix("sha256-raw:")
                    if actual.lower() != expected:
                        return False, f"certificate fingerprint mismatch: {actual}"
                request = (
                    f"GET {path} HTTP/1.1\r\nHost: {host}\r\n"
                    "Connection: close\r\nUser-Agent: fleet-derp-multi-watchdog/1\r\n\r\n"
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
        return True, f"HTTP {status}"
    except (OSError, ssl.SSLError, ValueError) as exc:
        return False, f"{type(exc).__name__}: {exc}"


def load_regions(path: str | Path = DEFAULT_CONFIG) -> list[dict[str, object]]:
    config_path = Path(path)
    try:
        data = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"无法读取 DERP 配置 {config_path}: {exc}") from exc
    rows = data.get("region")
    if not isinstance(rows, list) or not rows:
        raise ConfigError(f"DERP 配置没有 [[region]]: {config_path}")
    regions: list[dict[str, object]] = []
    seen: set[int] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ConfigError(f"region 必须是对象: {row!r}")
        rid = row.get("region_id")
        hostname = row.get("hostname")
        port = row.get("port", 8443)
        cert_name = row.get("cert_name", "")
        ipv4 = row.get("ipv4", "")
        if isinstance(rid, bool) or not isinstance(rid, int) or rid in seen:
            raise ConfigError(f"region_id 非法或重复: {row!r}")
        if not isinstance(hostname, str) or not hostname.strip():
            raise ConfigError(f"hostname 必须是非空字符串: {row!r}")
        stun_port = row.get("stun_port", DEFAULT_STUN_PORT)
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ConfigError(f"port 必须是 1..65535 整数: {row!r}")
        if isinstance(stun_port, bool) or not isinstance(stun_port, int) or not 1 <= stun_port <= 65535:
            raise ConfigError(f"stun_port 必须是 1..65535 整数: {row!r}")
        if not isinstance(cert_name, str) or not isinstance(ipv4, str):
            raise ConfigError(f"cert_name/ipv4 必须是字符串: {row!r}")
        pinned = cert_name.startswith("sha256-raw:")
        if pinned and ipv4 != hostname:
            raise ConfigError(f"region {rid} 指纹钉住时 ipv4 必须等于 hostname")
        if pinned:
            pin = cert_name.split(":", 1)[1]
            if not re.fullmatch(r"[0-9a-fA-F]{64}", pin):
                raise ConfigError(f"region {rid} 的 sha256-raw 指纹必须是 64 位十六进制")
        if not pinned and ipv4:
            raise ConfigError(f"region {rid} 未钉证书时 ipv4 必须为空")
        if not pinned and cert_name not in ("", hostname):
            raise ConfigError(f"region {rid} cert_name 必须为空或等于 hostname")
        seen.add(rid)
        regions.append({
            "region_id": rid,
            "code": str(row.get("code") or ""),
            "label": str(row.get("label") or f"region-{rid}"),
            "hostname": hostname,
            "port": port,
            "stun_port": stun_port,
            "cert_sha256": cert_name if pinned else None,
            "host_id": str(row.get("host_id") or "UNKNOWN"),
        })
    return regions


def probe_region(region: dict[str, object], timeout: float) -> dict[str, object]:
    started = time.monotonic()
    host = str(region["hostname"])
    https_ok, https_detail = probe_https(
        host, int(region["port"]), region.get("cert_sha256"), timeout
    )
    stun_ok, stun_detail = probe_stun(host, int(region["stun_port"]), timeout)
    return {
        "region_id": region["region_id"],
        "label": region["label"],
        "host_id": region["host_id"],
        "hostname": host,
        "port": region["port"],
        "stun_port": region["stun_port"],
        "https": {"ok": https_ok, "detail": https_detail},
        "stun": {"ok": stun_ok, "detail": stun_detail},
        "ok": https_ok and stun_ok,
        "latency_ms": round((time.monotonic() - started) * 1000, 1),
        "observed_at": int(time.time()),
    }


def probe_all(regions: list[dict[str, object]], timeout: float) -> dict[str, object]:
    results = [probe_region(region, timeout) for region in regions]
    failed = [int(item["region_id"]) for item in results if not item["ok"]]
    return {
        "schema_version": 1,
        "observed_at": int(time.time()),
        "region_count": len(results),
        "failed_regions": failed,
        "ok": not failed,
        "regions": {str(item["region_id"]): item for item in results},
    }


def _read_state(path: Path) -> dict[str, object]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(path: Path, state: dict[str, object]) -> None:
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
        target = url.replace("{msg}", urllib.parse.quote(message, safe=""))
        with urllib.request.urlopen(target, timeout=15) as response:
            if response.status >= 400:
                raise RuntimeError(f"push HTTP {response.status}")
        return
    request = urllib.request.Request(
        url,
        data=message.encode("utf-8"),
        method="POST",
        headers={"Title": "fleet-derp-multi-watchdog", "Priority": "high", "Tags": "rotating_light"},
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        if response.status >= 400:
            raise RuntimeError(f"push HTTP {response.status}")


def _safe_push_error(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTPError status={exc.code}"
    if isinstance(exc, urllib.error.URLError):
        return "URLError"
    if isinstance(exc, OSError):
        errno = getattr(exc, "errno", None)
        return f"{type(exc).__name__} errno={errno}" if errno is not None else type(exc).__name__
    if isinstance(exc, UnicodeError):
        return "UnicodeError"
    if isinstance(exc, RuntimeError):
        text = str(exc)
        if text == "push URL is empty":
            return "RuntimeError: push URL is empty"
        if text.startswith("push HTTP ") and text[10:].isdigit():
            return f"RuntimeError: push HTTP {text[10:]}"
        return "RuntimeError: push failed"
    return "push failed"


def _try_push(state: dict[str, object], path: Path, message: str, now: int) -> bool:
    try:
        _push(path, message)
    except (OSError, RuntimeError, UnicodeError) as exc:
        state["last_push_error"] = _safe_push_error(exc)
        state["last_push_at"] = now
        print(f"DERP multi 告警推送失败: {state['last_push_error']}", file=sys.stderr)
        return False
    state["last_push_error"] = None
    state["last_push_at"] = now
    return True


def _message(result: dict[str, object]) -> str:
    failed = result.get("failed_regions", [])
    return f"[CRIT] DERP 多 Region 外部探测失败 regions={failed}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    parser.add_argument("--state", default=DEFAULT_STATE)
    parser.add_argument("--push-url", default=DEFAULT_PUSH_URL)
    parser.add_argument("--timeout", type=float, default=8.0)
    parser.add_argument("--dry-run", action="store_true", help="不写状态、不发送告警")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = probe_all(load_regions(args.config), args.timeout)
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    if args.json:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    else:
        print(f"DERP regions={result['region_count']} failed={result['failed_regions']}")
    if args.dry_run:
        return 0 if result["ok"] else 1

    path = Path(args.state)
    state = _read_state(path)
    now = int(time.time())
    was_failed = bool(state.get("failed"))
    recovery_pending = bool(state.get("recovery_alert_pending"))
    state.update({"schema_version": 1, "failed": not result["ok"], "last_result": result})
    push_failed = False
    if result["ok"]:
        if was_failed or recovery_pending:
            push_failed = not _try_push(state, Path(args.push_url), "[恢复] DERP 多 Region 外部探测恢复", now)
        state["recovery_alert_pending"] = push_failed
        state["last_alert"] = None
    else:
        state["recovery_alert_pending"] = False
        last_alert = int(state.get("last_alert") or 0)
        if now - last_alert >= ALERT_REPEAT_SECONDS:
            push_failed = not _try_push(state, Path(args.push_url), _message(result), now)
            if not push_failed:
                state["last_alert"] = now
    _write_state(path, state)
    if push_failed:
        return 2
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
