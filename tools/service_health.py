#!/usr/bin/env python3
"""Observe registered DNS and HTTPS services from an approved fleet observer."""
from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# Allow isolated direct-script invocation to load only this checkout's local
# inventory helpers without consulting PYTHONPATH or user site-packages.
_TOOLS_DIR = str(Path(__file__).resolve().parent)
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

from fleetlib import INVENTORY, load_toml, validate_endpoints


LIFECYCLE_ENDPOINT_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,79}")
LIFECYCLE_MAX_ENDPOINTS = 256


def run_probe(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=8, check=False)


def check_system_address(address: str, name: str, *, run=run_probe) -> str:
    """Check the client's IPv4 resolver without changing the pinned service target."""
    resolver = (
        "import socket, sys\n"
        "records = socket.getaddrinfo(sys.argv[1], None, socket.AF_INET, socket.SOCK_STREAM)\n"
        "for address in sorted({record[4][0] for record in records}):\n"
        "    print(address)\n"
    )
    fqdn = name.rstrip(".").lower() + "."
    try:
        proc = run([sys.executable, "-I", "-c", resolver, fqdn])
    except subprocess.TimeoutExpired:
        return "TIMEOUT"
    except OSError:
        return "PROBE_UNAVAILABLE"
    addresses = set(proc.stdout.splitlines())
    if proc.returncode or not addresses:
        return "UNAVAILABLE"
    return "PASS" if addresses == {address} else "UNEXPECTED_ANSWER"


def dns_answer(output: str, name: str, kind: str, expected: str) -> str:
    if not re.search(r"\bstatus: NOERROR,", output):
        return "DNS_ERROR"
    flags = re.search(r"^;; flags: ([^;]+);", output, re.M)
    if not flags or "aa" not in flags[1].split():
        return "NOT_AUTHORITATIVE"
    records = [line.split() for line in output.splitlines() if line and not line.startswith(";")]
    matching = [
        rr for rr in records if len(rr) >= 5 and rr[0].rstrip(".").lower() == name.rstrip(".").lower()
        and rr[2:4] == ["IN", kind]
    ]
    if len(matching) != 1:
        return "UNEXPECTED_ANSWER"
    rr = matching[0]
    value = rr[4] if kind == "A" else rr[6] if len(rr) == 11 else ""
    return "PASS" if value == expected else "UNEXPECTED_ANSWER"


def check_dns(address: str, port: int, health: dict, *, run=run_probe) -> dict:
    queries = (
        (health["name"], "A", health["expected_a"]),
        (health["zone"], "SOA", str(health["soa_serial"])),
    )
    result = {}
    for transport, flag in (("udp", "+notcp"), ("tcp", "+tcp")):
        result[transport] = "PASS"
        for name, kind, expected in queries:
            args = [
                "/usr/bin/dig", f"@{address}", "-p", str(port), name, kind, flag,
                "+ignore", "+norecurse", "+noall", "+comments", "+answer", "+time=2", "+tries=1",
            ]
            try:
                proc = run(args)
                status = dns_answer(proc.stdout, name, kind, expected) if not proc.returncode else "QUERY_FAILED"
            except subprocess.TimeoutExpired:
                status = "TIMEOUT"
            except OSError:
                status = "PROBE_UNAVAILABLE"
            if status != "PASS":
                result[transport] = status
                break
    return result


def trusted_leaf_pem(directory: Path, digest: str) -> str | None:
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        return None
    path = directory / f"{digest}.pem"
    try:
        with path.open(encoding="ascii") as handle:
            pem = handle.read(65537)
        if len(pem) > 65536 or pem.count("-----BEGIN CERTIFICATE-----") != 1:
            return None
        actual = hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()
    except (OSError, ValueError):
        return None
    return pem if actual == digest else None


def trusted_leaf(directory: Path, digest: str) -> Path | None:
    if trusted_leaf_pem(directory, digest) is None:
        return None
    return directory / f"{digest}.pem"


def _fetch_pinned_https_json(address: str, port: int, health: dict, trust_dir: Path, path: str,
                             *, run, require_http_200: bool = False) -> tuple[str, object]:
    leaf = trusted_leaf(trust_dir, health["ca_sha256"].lower())
    if leaf is None:
        return "TRUST_UNAVAILABLE", None
    name = health["name"].rstrip(".").lower()
    args = [
        "/usr/bin/curl", "-q", "--noproxy", "*", "-fsS", "--max-time", "6", "--max-filesize", "262144",
        "--cacert", str(leaf), "--resolve", f"{name}:{port}:{address}",
    ]
    if require_http_200:
        args.extend(("--write-out", "\n%{http_code}"))
    args.append(f"https://{name}:{port}{path}")
    try:
        proc = run(args)
    except subprocess.TimeoutExpired:
        return "TIMEOUT", None
    except OSError:
        return "PROBE_UNAVAILABLE", None
    if proc.returncode in (51, 60):
        return "CERTIFICATE_INVALID", None
    if proc.returncode:
        return "REQUEST_FAILED", None
    raw = proc.stdout
    if require_http_200:
        raw, _, status = raw.rpartition("\n")
        if status != "200":
            return "REQUEST_FAILED", None
    try:
        return "PASS", json.loads(raw)
    except (ValueError, RecursionError):
        return "INVALID_RESPONSE", None


def check_https(address: str, port: int, health: dict, trust_dir: Path, *, run=run_probe) -> str:
    result, body = _fetch_pinned_https_json(address, port, health, trust_dir, health["path"], run=run)
    if result != "PASS":
        return result
    if not isinstance(body, dict) or body.get("source") != health["source"]:
        return "UNEXPECTED_SOURCE"
    return "PASS" if body.get("stale") is False else "STALE"


def _gateway_liveness(body: object, expected_node: str) -> str:
    if not isinstance(body, dict):
        return "INVALID_RESPONSE"
    identity = (body.get("role"), body.get("service"), body.get("node"))
    if identity != ("network", "nginx", expected_node):
        return "UNEXPECTED_SOURCE"
    return "PASS" if body.get("status") == "up" else "UNAVAILABLE"


def _gateway_readiness(body: object, expected_source: str) -> str:
    if not isinstance(body, dict):
        return "INVALID_RESPONSE"
    if body.get("source") != expected_source:
        return "UNEXPECTED_SOURCE"
    age = body.get("age_seconds")
    if type(age) not in (int, float) or not 0 <= age < float("inf"):
        return "INVALID_RESPONSE"
    if age > 900 or body.get("status") == "stale":
        return "STALE"
    return "PASS" if body.get("status") == "up" else "UNAVAILABLE"


def check_gateway(address: str, port: int, health: dict, trust_dir: Path, *, run=run_probe) -> dict:
    gateway = health["gateway"]
    liveness, live_body = _fetch_pinned_https_json(
        address, port, health, trust_dir, gateway["liveness_path"], run=run, require_http_200=True,
    )
    readiness, ready_body = _fetch_pinned_https_json(
        address, port, health, trust_dir, gateway["readiness_path"], run=run, require_http_200=True,
    )
    return {
        "liveness": _gateway_liveness(live_body, gateway["node"]) if liveness == "PASS" else liveness,
        "readiness": _gateway_readiness(ready_body, health["source"]) if readiness == "PASS" else readiness,
    }


def check_tls_expiry(address: str, port: int, health: dict, trust_dir: Path) -> str:
    digest = health["ca_sha256"].lower()
    pem = trusted_leaf_pem(trust_dir, digest)
    if pem is None:
        return "TRUST_UNAVAILABLE"

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    try:
        context.load_verify_locations(cadata=pem)
    except (OSError, ValueError):
        return "TRUST_UNAVAILABLE"

    name = health["name"].rstrip(".").lower()
    timeout = 4
    deadline = time.monotonic() + timeout
    try:
        with socket.create_connection((address, port), timeout=timeout) as connection:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return "TIMEOUT"
            connection.settimeout(remaining)
            with context.wrap_socket(connection, server_hostname=name) as tls:
                peer = tls.getpeercert(binary_form=True)
                if peer is None or hashlib.sha256(peer).hexdigest() != digest:
                    return "CERTIFICATE_INVALID"
                certificate = tls.getpeercert()
    except ssl.SSLCertVerificationError:
        return "CERTIFICATE_INVALID"
    except TimeoutError:
        return "TIMEOUT"
    except OSError:
        return "REQUEST_FAILED"

    try:
        remaining = ssl.cert_time_to_seconds(certificate["notAfter"]) - time.time()
    except (KeyError, TypeError, ValueError):
        return "INVALID_RESPONSE"
    if remaining <= 0:
        return "CERTIFICATE_INVALID"
    return "CERTIFICATE_EXPIRING" if remaining <= health["expiry_warn_days"] * 86400 else "PASS"


def observe(hosts: list[dict], endpoints: list[dict], trust_dir: Path) -> dict:
    by_host = {row["id"]: row for row in hosts}
    results = {}
    for row in endpoints:
        health = row.get("health")
        if not health or row.get("status", "active") != "active":
            continue
        host = by_host[row["host"]]
        gateway_checks = None
        try:
            address = str(ipaddress.IPv4Address(host.get("tailnet_ip")))
        except (ipaddress.AddressValueError, TypeError):
            checks = {"address": "UNAVAILABLE"}
        else:
            checks = {"address": "PASS"}
            if health["type"] == "dns":
                checks.update(check_dns(address, row["port"], health))
            else:
                checks["address"] = check_system_address(address, health["name"])
                checks["https"] = check_https(address, row["port"], health, trust_dir)
                if "gateway" in health:
                    gateway_checks = check_gateway(address, row["port"], health, trust_dir)
                    if checks["https"] == "PASS":
                        checks["https"] = next((result for result in gateway_checks.values() if result != "PASS"), "PASS")
                if "expiry_warn_days" in health:
                    checks["tls_expiry"] = check_tls_expiry(address, row["port"], health, trust_dir)
        results[row["id"]] = {
            "host": row["host"],
            "status": "PASS" if set(checks.values()) == {"PASS"} else "DEGRADED",
            "checks": checks,
            "observed_at": time.time(),
        }
        if gateway_checks is not None:
            results[row["id"]]["gateway_checks"] = gateway_checks
    return {"schema": 1, "observer": socket.gethostname(), "observed_at": time.time(), "endpoints": results}


def endpoint_lifecycle(endpoints: list[dict]) -> dict[str, list[str]]:
    """Project approved health endpoints from the validated inventory."""
    lifecycle = {"active": [], "retired": []}
    for endpoint in endpoints:
        status = endpoint.get("status", "active")
        if status not in lifecycle or not endpoint.get("health"):
            continue
        endpoint_id = endpoint["id"]
        if not isinstance(endpoint_id, str) or LIFECYCLE_ENDPOINT_ID.fullmatch(endpoint_id) is None:
            raise ValueError(f"invalid lifecycle endpoint id: {endpoint_id!r}")
        lifecycle[status].append(endpoint_id)
    count = len(lifecycle["active"]) + len(lifecycle["retired"])
    if count == 0:
        raise ValueError("no active or retired health endpoints")
    if count > LIFECYCLE_MAX_ENDPOINTS:
        raise ValueError(f"at most {LIFECYCLE_MAX_ENDPOINTS} lifecycle endpoints are supported")
    return {status: sorted(ids) for status, ids in lifecycle.items()}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, default=INVENTORY)
    parser.add_argument("--trust-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--emit-lifecycle", action="store_true", help="include active and retired health endpoint IDs")
    args = parser.parse_args()
    inventory = load_toml(args.inventory)
    hosts = inventory["host"]
    endpoints = inventory.get("endpoint", [])
    errors = validate_endpoints(hosts, endpoints)
    if errors:
        parser.error("\n".join(errors))
    lifecycle = None
    if args.emit_lifecycle:
        try:
            lifecycle = endpoint_lifecycle(endpoints)
        except ValueError as error:
            parser.error(str(error))
    snapshot = observe(hosts, endpoints, args.trust_dir)
    if lifecycle is not None:
        snapshot["lifecycle"] = lifecycle
    data = json.dumps(snapshot, indent=2) + "\n"
    if args.output is None:
        print(data, end="")
    else:
        with tempfile.NamedTemporaryFile("w", dir=args.output.parent, prefix=".service-health-", delete=False) as temp:
            path = Path(temp.name)
            try:
                temp.write(data)
                temp.close()
                os.replace(path, args.output)
            finally:
                path.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
