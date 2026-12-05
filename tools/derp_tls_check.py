#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""按本机生效地图探测在册 DERP 中继，核验 TLS 后读取 /derp/probe。

结果原子写入 <state>/derp_tls.json。加 --notify 时沿用 Fleet Ops 告警通道。
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import math
import os
import re
import select
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable

import notify
from fleetlib import local_host_id, state_dir as default_state_dir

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
CUSTOM_REGIONS = range(900, 1000)
MAP_TIMEOUT = 5.0
MAP_MAX_BYTES = 1024 * 1024
PROBE_RESULT_MAX_BYTES = 4096
PROBE_STARTUP_SLACK = 1.0


def unique_fields(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate JSON field")
        result[name] = value
    return result


def reject_json_constant(_value):
    raise ValueError("non-finite JSON value")


def read_command_output(argv: list[str], timeout: float, max_bytes: int) -> bytes:
    deadline = time.monotonic() + timeout
    proc = subprocess.Popen(
        argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, start_new_session=True,
    )
    assert proc.stdout is not None
    success = False
    try:
        output = bytearray()
        fd = proc.stdout.fileno()
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
                raise TimeoutError("child stdout read timed out")
            part = os.read(fd, min(65536, max_bytes + 1 - len(output)))
            if not part:
                break
            output.extend(part)
            if len(output) > max_bytes:
                raise ValueError("child stdout is oversized")
        rc = proc.wait(timeout=time_left(deadline))
        if rc != 0:
            raise ValueError(f"child exited with status {rc}")
        success = True
        return bytes(output)
    finally:
        proc.stdout.close()
        if not success:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                proc.wait(timeout=0.25)
            except subprocess.TimeoutExpired:
                pass


def read_effective_map() -> object:
    wrapper = Path.home() / ".local/bin/tailscale"
    if wrapper.exists() or wrapper.is_symlink():
        if not wrapper.is_file() or not os.access(wrapper, os.X_OK):
            raise OSError("Tailscale local wrapper is not executable")
        cli = str(wrapper)
    else:
        cli = shutil.which("/usr/bin/tailscale") or shutil.which("tailscale")
        if cli is None:
            raise FileNotFoundError("Tailscale CLI unavailable")
    output = read_command_output([cli, "debug", "derp-map"], MAP_TIMEOUT, MAP_MAX_BYTES)
    return json.loads(output, object_pairs_hook=unique_fields, parse_constant=reject_json_constant)


def node_matches(node: object, endpoint: dict[str, object]) -> bool:
    if not isinstance(node, dict):
        return False
    pin = endpoint.get("cert_sha256")
    hostname = endpoint["hostname"]
    cert_names = (f"sha256-raw:{pin}",) if pin else ("", hostname)
    derp_port = node.get("DERPPort", 0)
    stun_port = node.get("STUNPort", 0)
    return (
        type(node.get("RegionID")) is int
        and node["RegionID"] == endpoint["region_id"]
        and node.get("HostName") == hostname
        and node.get("IPv4", "") == (hostname if pin else "")
        and node.get("IPv6", "") == ""
        and node.get("CertName", "") in cert_names
        and type(derp_port) is int
        and (derp_port or 443) == endpoint["port"]
        and type(stun_port) is int
        and stun_port in (0, 3478)
        and node.get("STUNOnly", False) is False
        and node.get("InsecureForTests", False) is False
    )


def select_endpoints(effective: object) -> tuple[list[dict[str, object]], list[int], list[int]]:
    if not isinstance(effective, dict) or not isinstance(effective.get("Regions"), dict):
        raise ValueError("DERP map is malformed")
    regions = effective["Regions"]
    if any(
        not isinstance(key, str) or re.fullmatch(r"[1-9][0-9]{0,15}", key) is None or int(key) >= 2**53
        for key in regions
    ):
        raise ValueError("DERP map has invalid region ids")
    expected = {ep["region_id"]: ep for ep in DERP_ENDPOINTS}
    matched = set()
    unsupported = set()
    for key, region in regions.items():
        region_id = int(key)
        if region_id not in CUSTOM_REGIONS:
            continue
        if (
            region_id not in expected or not isinstance(region, dict)
            or type(region.get("RegionID")) is not int or region["RegionID"] != region_id
            or region.get("NoMeasureNoHome", False) is not False
        ):
            unsupported.add(region_id)
            continue
        nodes = region.get("Nodes")
        if not isinstance(nodes, list) or len(nodes) != 1 or not node_matches(nodes[0], expected[region_id]):
            unsupported.add(region_id)
            continue
        matched.add(region_id)
    return [ep for rid, ep in expected.items() if rid in matched], sorted(expected.keys() - matched), sorted(unsupported)


def time_left(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("DERP probe deadline exceeded")
    return remaining


def pinned_cert_days_left(der: bytes, deadline: float) -> float:
    # CERT_NONE 的 getpeercert() 不返回日期。只给本机 OpenSSL 已核验的公开 DER 叶证书。
    dates = subprocess.run(
        ["/usr/bin/openssl", "x509", "-inform", "DER", "-noout", "-dates"],
        input=der, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=time_left(deadline),
    ).stdout.decode("ascii")
    lines = dates.splitlines()
    fields = dict(line.split("=", 1) for line in lines)
    if len(lines) != 2 or fields.keys() != {"notBefore", "notAfter"}:
        raise ValueError("pinned certificate dates unavailable")
    begins, expires = (ssl.cert_time_to_seconds(fields[name]) for name in ("notBefore", "notAfter"))
    now = time.time()
    if not begins <= now <= expires:
        raise ValueError("pinned certificate is outside its validity period")
    return round((expires - now) / 86400, 1)


def probe_http_status(sock: ssl.SSLSocket, host: str, port: int, deadline: float) -> int:
    request = f"GET /derp/probe HTTP/1.1\r\nHost: {host}:{port}\r\nConnection: close\r\n\r\n"
    sock.settimeout(time_left(deadline))
    sock.sendall(request.encode("ascii"))
    line = bytearray()
    while b"\r\n" not in line and len(line) < 1024:
        sock.settimeout(time_left(deadline))
        data = sock.recv(min(256, 1024 - len(line)))
        if not data:
            break
        line.extend(data)
    status_line, ending, _ = line.partition(b"\r\n")
    match = re.fullmatch(rb"HTTP/1\.[01] ([1-5][0-9]{2})(?: [^\r\n]*)?", status_line)
    if not ending or match is None:
        raise ValueError("invalid /derp/probe HTTP response")
    return int(match.group(1))


def probe_endpoint(
    host: str,
    port: int = 8443,
    timeout: float = 5.0,
    *,
    cert_sha256: str | None = None,
) -> dict[str, object]:
    """核验 TLS 证书后再发健康请求。钉扎使用整张叶证书及其有效期。"""
    t0 = time.monotonic()
    deadline = t0 + timeout
    phase = "TCP"
    status = None
    days_left = None
    error = None
    try:
        with socket.create_connection((host, port), timeout=time_left(deadline)) as sock:
            phase = "TLS"
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            if cert_sha256:
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
            else:
                ctx.load_default_certs()
            sock.settimeout(time_left(deadline))
            with ctx.wrap_socket(sock, server_hostname=None if cert_sha256 else host) as tls:
                if cert_sha256:
                    phase = "CERT_PIN"
                    der = tls.getpeercert(binary_form=True)
                    if not der or not hmac.compare_digest(hashlib.sha256(der).hexdigest(), cert_sha256):
                        raise ValueError("pinned certificate digest mismatch")
                    phase = "CERT_TIME"
                    days_left = pinned_cert_days_left(der, deadline)
                else:
                    cert = tls.getpeercert() or {}
                    not_after = cert.get("notAfter")
                    if not_after:
                        days_left = round((ssl.cert_time_to_seconds(not_after) - time.time()) / 86400, 1)
                phase = "HTTP"
                status = probe_http_status(tls, host, port, deadline)
                if status != 200:
                    raise ValueError(f"/derp/probe returned HTTP {status}")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        error = f"{type(exc).__name__}: {exc}"[:200]
    return {
        "ok": error is None,
        "latency_ms": round((time.monotonic() - t0) * 1000, 1),
        "cert_days_left": days_left,
        "error": error,
        "phase": phase,
        "http_status": status,
    }


def probe_region(endpoint: dict[str, object], timeout: float) -> dict[str, object]:
    pin = endpoint.get("cert_sha256")
    kwargs = {"cert_sha256": str(pin)} if pin else {}
    return probe_endpoint(str(endpoint["hostname"]), int(endpoint["port"]), timeout, **kwargs)


def validate_child_probe_result(result: object) -> dict[str, object]:
    if not isinstance(result, dict) or result.keys() != {
        "ok", "latency_ms", "cert_days_left", "error", "phase", "http_status",
    }:
        raise ValueError("invalid isolated probe payload")
    ok = result["ok"]
    latency, days = result["latency_ms"], result["cert_days_left"]
    phase, status = result["phase"], result["http_status"]
    error = result["error"]
    if (
        type(ok) is not bool
        or type(latency) not in (int, float) or not math.isfinite(latency) or latency < 0
        or (days is not None and (type(days) not in (int, float) or not math.isfinite(days)))
        or phase not in ("TCP", "TLS", "CERT_PIN", "CERT_TIME", "HTTP")
        or (status is not None and (type(status) is not int or not 100 <= status <= 599))
        or (ok and (phase != "HTTP" or status != 200 or error is not None))
        or (not ok and (not isinstance(error, str) or not 0 < len(error) <= 200))
    ):
        raise ValueError("invalid isolated probe evidence")
    return result


def run_probe_child(endpoint: dict[str, object], timeout: float) -> dict[str, object]:
    # DNS 解析和多地址连接受整个子进程的限时约束。
    t0 = time.monotonic()
    argv = [
        sys.executable, "-B", str(Path(__file__).resolve()),
        "--probe-region", str(endpoint["region_id"]), "--timeout", str(timeout),
    ]
    try:
        raw = read_command_output(argv, timeout + PROBE_STARTUP_SLACK, PROBE_RESULT_MAX_BYTES)
        result = json.loads(raw, object_pairs_hook=unique_fields, parse_constant=reject_json_constant)
        return validate_child_probe_result(result)
    except (TimeoutError, subprocess.TimeoutExpired):
        phase, error = "DEADLINE", "isolated DERP probe exceeded the time limit"
    except (OSError, ValueError, subprocess.SubprocessError, RecursionError, OverflowError):
        phase, error = "PROBE", "isolated DERP probe failed or returned invalid evidence"
    return {
        "ok": False, "latency_ms": round((time.monotonic() - t0) * 1000, 1),
        "cert_days_left": None, "error": error, "phase": phase, "http_status": None,
    }


def write_result(directory: Path, out: dict[str, object]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    state = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, prefix=".derp_tls.", delete=False)
    tmp = Path(state.name)
    try:
        with state:
            json.dump(out, state, ensure_ascii=False, indent=2)
        tmp.replace(directory / "derp_tls.json")
    finally:
        tmp.unlink(missing_ok=True)


def update_alerts(out: dict, map_host: str, cert_warn_days: float) -> None:
    results = out["endpoints"]
    if out["map_status"] == "UNAVAILABLE":
        notify.send(map_host, "derp-map", "crit", "无法读取本机生效的 DERP 地图")
    elif out["map_status"] == "DRIFT":
        notify.send(
            map_host, "derp-map", "warn" if results else "crit",
            f"DERP 地图监控缺少在册区域 {out['missing_regions']}，含未支持区域 {out['unsupported_regions']}",
        )
    else:
        notify.resolve(map_host, "derp-map")
    fail_sev = "crit" if out["failed_count"] >= 2 else "warn"
    for item in results:
        hid = str(item["host_id"])
        label = str(item["label"])
        hostname = str(item["hostname"])
        port = int(item["port"])
        if not item["ok"]:
            notify.send(
                hid, "derp-tls", fail_sev,
                f"{label} ({hostname}:{port}) DERP 拨测失败: {item['error']} (通过 {out['ok_count']}/{out['total']})",
            )
            continue
        notify.resolve(hid, "derp-tls")
        days = item.get("cert_days_left")
        if days is None:
            continue
        if float(days) < cert_warn_days:
            notify.send(hid, "derp-cert", "warn", f"{label} ({hostname}) 证书将在 {float(days):.1f} 天后过期")
        else:
            notify.resolve(hid, "derp-cert")


def run(
    *,
    notify_on: bool = False,
    probe_fn: Callable[..., dict[str, object]] | None = None,
    state_dir: Path | None = None,
    cert_warn_days: float = 14.0,
    timeout: float = 5.0,
    map_reader: Callable[[], object] = read_effective_map,
    map_alert_host: str | None = None,
) -> dict[str, object]:
    """筛出地图中可证明一致的端点，保留未确认端点的既有告警状态。"""
    try:
        endpoints, missing_regions, unsupported_regions = select_endpoints(map_reader())
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        endpoints, missing_regions, unsupported_regions = [], [], []
        map_status = "UNAVAILABLE"
    else:
        map_status = "DRIFT" if missing_regions or unsupported_regions else "OK"
    results = []
    for endpoint in endpoints:
        if probe_fn is None:
            reading = run_probe_child(endpoint, timeout)
        else:
            pin = endpoint.get("cert_sha256")
            kwargs = {"cert_sha256": str(pin)} if pin else {}
            reading = probe_fn(str(endpoint["hostname"]), int(endpoint["port"]), timeout, **kwargs)
        results.append({**endpoint, **reading})
    total = len(results)
    ok_count = sum(bool(item["ok"]) for item in results)
    out = {
        "ts": time.time(),
        "ok_count": ok_count,
        "failed_count": total - ok_count,
        "total": total,
        "endpoints": results,
        "map_status": map_status,
        "missing_regions": missing_regions,
        "unsupported_regions": unsupported_regions,
    }
    write_result(state_dir if state_dir is not None else default_state_dir(), out)
    if notify_on:
        update_alerts(out, map_alert_host or local_host_id() or socket.gethostname().split(".")[0], cert_warn_days)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--notify", action="store_true", help="将失败/恢复结果同步到 fleet-ops 告警引擎")
    ap.add_argument("--json", action="store_true", help="输出 JSON 格式结果")
    ap.add_argument("--timeout", type=float, default=5.0, help="单端点探测超时秒数（默认 5.0）")
    ap.add_argument("--probe-region", type=int, choices=(900, 901), help=argparse.SUPPRESS)
    args = ap.parse_args()
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        ap.error("--timeout 必须为有限正数")
    if args.probe_region is not None:
        endpoint = next(ep for ep in DERP_ENDPOINTS if ep["region_id"] == args.probe_region)
        print(json.dumps(probe_region(endpoint, args.timeout), ensure_ascii=False, allow_nan=False))
        return 0

    out = run(notify_on=args.notify, timeout=args.timeout)
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(f"DERP 探测完成，地图 {out['map_status']}，可用 {out['ok_count']}/{out['total']}")
        for item in out["endpoints"]:
            if item["ok"]:
                days = item["cert_days_left"]
                cert_desc = f"证书余 {days} 天" if days is not None else "证书余期未知"
                print(f"[OK] {item['label']} ({item['hostname']}:{item['port']}) {item['latency_ms']}ms {cert_desc}")
            else:
                print(f"[FAIL] {item['label']} ({item['hostname']}:{item['port']}) {item['latency_ms']}ms {item['error']}")
    return {"OK": 0, "UNAVAILABLE": 2, "DRIFT": 3}[out["map_status"]]


if __name__ == "__main__":
    sys.exit(main())
