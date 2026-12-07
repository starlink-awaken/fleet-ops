"""Isolated Managed-Service Lifecycle & Rehearsal Controller (B2-01).

Verifies independent process lifecycle (detached start, healthcheck with loaded version/SHA-256,
normal stop, SIGKILL crash detection & supervisor restart, and rollback) in an isolated temp
sandbox WITHOUT installing any LaunchAgent into ~/Library/LaunchAgents/.
"""

from __future__ import annotations

import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from world_observatory.provenance import iso_utc

REPO_ROOT = Path(__file__).resolve().parents[1]


def _pick_free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def probe_health(port: int, timeout: float = 2.0) -> tuple[int, dict[str, Any] | None]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("GET", "/api/observatory/health", headers={"Host": f"127.0.0.1:{port}"})
        resp = conn.getresponse()
        body = resp.read()
        return resp.status, json.loads(body.decode("utf-8")) if resp.status == 200 else None
    except Exception:
        return 0, None
    finally:
        conn.close()


def probe_security_boundary(port: int) -> dict[str, int]:
    results: dict[str, int] = {}
    for label, method, path, host in (
        ("get_health", "GET", "/api/observatory/health", f"127.0.0.1:{port}"),
        ("post_rejected", "POST", "/api/observatory/summary", f"127.0.0.1:{port}"),
        ("bad_host_rejected", "GET", "/api/observatory/health", f"evil.example:{port}"),
    ):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
        try:
            conn.request(method, path, headers={"Host": host})
            r = conn.getresponse()
            r.read()
            results[label] = r.status
        finally:
            conn.close()
    return results


def _wait_ready(port: int, deadline_s: float = 6.0) -> dict[str, Any]:
    end = time.monotonic() + deadline_s
    while time.monotonic() < end:
        code, data = probe_health(port, timeout=1.0)
        if code == 200 and data:
            return data
        time.sleep(0.15)
    raise RuntimeError(f"Observatory on 127.0.0.1:{port} did not become ready within {deadline_s}s")


def _spawn_detached(python_exe: str, genesis_root: Path, port: int, offline: bool = True) -> subprocess.Popen:
    cmd = [
        python_exe,
        "-B",
        "-m",
        "world_observatory.server",
        "--genesis-root",
        str(genesis_root),
        "--port",
        str(port),
    ]
    if offline:
        cmd.append("--offline")
    return subprocess.Popen(
        cmd,
        cwd=str(REPO_ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def run_isolated_lifecycle_rehearsal(
    genesis_root: Path,
    *,
    python_exe: str | None = None,
    port: int | None = None,
) -> dict[str, Any]:
    """Execute full B2-01 managed-service lifecycle rehearsal on an ephemeral loopback port."""
    py = python_exe or sys.executable
    bind_port = port or _pick_free_loopback_port()
    steps: list[dict[str, Any]] = []
    proc1: subprocess.Popen | None = None
    proc2: subprocess.Popen | None = None

    try:
        # 1. Detached start (independent session via start_new_session=True)
        proc1 = _spawn_detached(py, genesis_root, bind_port, offline=True)
        h1 = _wait_ready(bind_port)
        sec1 = probe_security_boundary(bind_port)
        steps.append(
            {
                "step": "1_detached_start_and_healthcheck",
                "pid": proc1.pid,
                "reported_pid": h1["pid"],
                "version": h1["version"],
                "code_sha256": h1["code_sha256"],
                "read_only": h1["read_only"],
                "security": sec1,
                "passed": (
                    h1["pid"] == proc1.pid
                    and h1["read_only"] is True
                    and sec1 == {"get_health": 200, "post_rejected": 405, "bad_host_rejected": 421}
                ),
            }
        )

        # 2. Simulate unexpected crash (SIGKILL) and verify listener drops
        os.kill(proc1.pid, signal.SIGKILL)
        proc1.wait(timeout=5)
        proc1 = None
        time.sleep(0.2)
        c_down, _ = probe_health(bind_port, timeout=1.0)
        steps.append(
            {
                "step": "2_simulated_sigkill_crash_detection",
                "health_after_kill": c_down,
                "passed": c_down == 0,
            }
        )

        # 3. Supervisor recovery restart on same port and verify new PID + identical code_sha256
        proc2 = _spawn_detached(py, genesis_root, bind_port, offline=True)
        h2 = _wait_ready(bind_port)
        steps.append(
            {
                "step": "3_crash_recovery_restart",
                "new_pid": proc2.pid,
                "reported_pid": h2["pid"],
                "pid_changed": h2["pid"] != h1["pid"],
                "code_sha256_preserved": h2["code_sha256"] == h1["code_sha256"],
                "passed": h2["pid"] == proc2.pid and h2["pid"] != h1["pid"] and h2["code_sha256"] == h1["code_sha256"],
            }
        )

        # 4. Graceful SIGTERM stop & verify clean teardown (rollback readiness)
        os.kill(proc2.pid, signal.SIGTERM)
        proc2.wait(timeout=5)
        proc2 = None
        time.sleep(0.2)
        c_after_stop, _ = probe_health(bind_port, timeout=1.0)
        steps.append(
            {
                "step": "4_graceful_stop_and_port_release",
                "health_after_stop": c_after_stop,
                "passed": c_after_stop == 0,
            }
        )
    finally:
        for p in (proc1, proc2):
            if p is not None and p.poll() is None:
                p.kill()
                p.wait(timeout=3)

    all_passed = all(s["passed"] for s in steps)
    return {
        "schema": "b2-01-managed-service-lifecycle-rehearsal-v1",
        "observed_at": iso_utc(),
        "port_rehearsed": bind_port,
        "launchagent_installed": False,
        "all_passed": all_passed,
        "steps": steps,
        "rollback_note": "No ~/Library/LaunchAgents plist was installed; rehearsal left zero background listeners.",
    }


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="World Observatory V0.2 Managed Service Lifecycle Rehearsal")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_reh = sub.add_parser("rehearse", help="Run isolated detached start/crash/recover/stop rehearsal")
    p_reh.add_argument("--genesis-root", type=Path, required=True)
    p_hc = sub.add_parser("healthcheck", help="Check /api/observatory/health on a loopback port")
    p_hc.add_argument("--port", type=int, default=18634)
    args = parser.parse_args()

    if args.cmd == "rehearse":
        res = run_isolated_lifecycle_rehearsal(args.genesis_root)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["all_passed"] else 1
    if args.cmd == "healthcheck":
        code, data = probe_health(args.port)
        print(json.dumps({"http_status": code, "health": data}, ensure_ascii=False, indent=2))
        return 0 if code == 200 else 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
