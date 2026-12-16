"""Executable Runtime/ABI Preflight Gate.

Directly applies Genesis engineering experience candidate
`wg.p04.experience.r3-python-abi-preflight` (P04-MEM-002) in a read-only,
fail-closed preflight check before launching candidate services or tests.
"""

from __future__ import annotations

import importlib
import json
import platform
import socket
import sys
import sysconfig
from dataclasses import asdict, dataclass
from typing import Iterable

from world_observatory.provenance import iso_utc

DEFAULT_REQUIRED_MODULES = (
    "json",
    "hashlib",
    "http.server",
    "http.client",
    "urllib.parse",
    "pathlib",
)
OPTIONAL_MODULES = ("yaml",)

MIN_PYTHON = (3, 10)
KNOWN_INCOMPATIBLE_EXT_ABIS = frozenset(("cpython-315",))


@dataclass
class PreflightResult:
    experience_ref: str
    observed_at: str
    python_version: str
    python_executable: str
    abi_tag: str
    platform_machine: str
    min_python_ok: bool
    abi_compatible: bool
    missing_modules: list[str]
    optional_missing_modules: list[str]
    port_checked: int | None
    port_available: bool | None
    passed: bool
    reasons: list[str]


def check_port_available(host: str, port: int) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) != 0
    finally:
        sock.close()


def run_preflight(
    *,
    required_modules: Iterable[str] = DEFAULT_REQUIRED_MODULES,
    bind_port: int | None = None,
    bind_host: str = "127.0.0.1",
    allow_experimental_abi: bool = False,
) -> PreflightResult:
    """Validate interpreter ABI, required imports, and optional loopback port."""
    ver = sys.version_info
    min_ok = (ver.major, ver.minor) >= MIN_PYTHON
    abi_tag = sysconfig.get_config_var("SOABI") or f"cpython-{ver.major}{ver.minor}"
    short_abi = f"cpython-{ver.major}{ver.minor}"
    abi_ok = allow_experimental_abi or (short_abi not in KNOWN_INCOMPATIBLE_EXT_ABIS)

    missing: list[str] = []
    for mod in required_modules:
        try:
            importlib.import_module(mod)
        except Exception:
            missing.append(mod)

    optional_missing: list[str] = []
    for mod in OPTIONAL_MODULES:
        try:
            importlib.import_module(mod)
        except Exception:
            optional_missing.append(mod)

    port_avail: bool | None = None
    if bind_port is not None:
        port_avail = check_port_available(bind_host, bind_port)

    reasons: list[str] = []
    if not min_ok:
        reasons.append(f"Python {ver.major}.{ver.minor} below minimum {MIN_PYTHON[0]}.{MIN_PYTHON[1]}")
    if not abi_ok:
        reasons.append(
            f"ABI {short_abi} flagged incompatible by wg.p04.experience.r3-python-abi-preflight"
        )
    if missing:
        reasons.append(f"Missing required modules: {', '.join(missing)}")
    if port_avail is False:
        reasons.append(f"Loopback port {bind_host}:{bind_port} already in use")

    passed = min_ok and abi_ok and not missing and (port_avail is not False)
    return PreflightResult(
        experience_ref="wg.p04.experience.r3-python-abi-preflight",
        observed_at=iso_utc(),
        python_version=platform.python_version(),
        python_executable=sys.executable,
        abi_tag=str(abi_tag),
        platform_machine=platform.machine(),
        min_python_ok=min_ok,
        abi_compatible=abi_ok,
        missing_modules=missing,
        optional_missing_modules=optional_missing,
        port_checked=bind_port,
        port_available=port_avail,
        passed=passed,
        reasons=reasons,
    )


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Genesis Track-B-AGY runtime/ABI preflight gate")
    parser.add_argument("--port", type=int, default=None, help="Optional loopback port availability check")
    parser.add_argument("--allow-experimental-abi", action="store_true")
    args = parser.parse_args()
    res = run_preflight(bind_port=args.port, allow_experimental_abi=args.allow_experimental_abi)
    print(json.dumps(asdict(res), ensure_ascii=False, indent=2))
    return 0 if res.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
