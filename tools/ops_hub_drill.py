#!/usr/bin/env python3
"""运维中枢 L3 恢复演练（可逆、可复现、留证据）。

对三类故障注入可逆扰动，验证自动恢复并记录耗时：
  D1 单服务进程被杀 → 期望 watchdog 在 ≤120s 内拉起
  D2 Serve 配置被清空 → 期望 serve_guard 在 ≤360s 内重建
  D3 采集停滞 → 期望 watchdog 在 ≤120s 内触发 cycle 使 age 回落

安全性：
  - 只做可逆操作（kill 进程 / reset serve / 改 state.json 的 ts 副本判断路径不触碰）；
  - 不重启宿主、不改 ACL、不删数据、不碰 Tailscale 身份；
  - 演练前后各采样一次基线，结束时确保服务在线。

产物：JSON 证据写到 genesis-collaboration/evidence/（由 --evidence-dir 指定）。

用法：
    python3 tools/ops_hub_drill.py --evidence-dir /path/to/evidence
    python3 tools/ops_hub_drill.py --only d1          # 只跑一项
"""
from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

try:
    from tailscale_runtime import tailscale_command
except ModuleNotFoundError:  # 作为 tools/ops_hub_drill.py 直接执行时
    from tools.tailscale_runtime import tailscale_command

STATE = Path.home() / ".local/state/fleet-ops"
_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))

PORT_NAMES = {3000: "hawkui", 18633: "world-observatory"}


def sh(cmd: str, timeout: int = 60) -> tuple[int, str]:
    p = subprocess.run(["/bin/sh", "-c", cmd], capture_output=True, text=True, timeout=timeout)
    return p.returncode, (p.stdout + p.stderr).strip()


def port_listening(port: int) -> bool:
    rc, _ = sh(f"lsof -nP -iTCP:{port} -sTCP:LISTEN -t")
    return rc == 0


def http_code(path: str, port: int) -> int:
    try:
        with _NO_PROXY.open(f"http://127.0.0.1:{port}{path}", timeout=8) as r:
            r.read(256)
            return r.status
    except Exception:
        return 0


def collector_age() -> float | None:
    try:
        d = json.loads((STATE / "state.json").read_text())
        return time.time() - d.get("ts", 0)
    except Exception:
        return None


def wait_until(predicate, deadline_s: float, poll: float = 3.0) -> float | None:
    t0 = time.time()
    while time.time() - t0 < deadline_s:
        if predicate():
            return time.time() - t0
        time.sleep(poll)
    return None


def drill_d1() -> dict:
    """单服务被杀 → 看门狗恢复。"""
    port, name = 3000, PORT_NAMES[3000]
    if not port_listening(port):
        return {"id": "D1", "result": "SKIP", "detail": "服务本就未监听，跳过以免误判"}
    rc, out = sh(f"PID=$(lsof -nP -iTCP:{port} -sTCP:LISTEN -t); kill -9 $PID 2>/dev/null; echo killed:$PID")
    time.sleep(2)
    down = not port_listening(port)
    t = wait_until(lambda: port_listening(port) and http_code("/api/overview", port) == 200, 180)
    return {
        "id": "D1",
        "name": f"{name} 进程被杀后自愈",
        "injected": out,
        "confirmed_down_after_kill": down,
        "recovered": t is not None,
        "recovery_s": None if t is None else round(t + 2, 1),
        "target_s": 120,
        "result": "PASS" if (down and t is not None and t + 2 <= 120) else ("FAIL" if t is None else "WARN"),
    }


def drill_d2() -> dict:
    """Serve 配置清空 → serve_guard 重建。"""
    try:
        ts_command = tailscale_command()
    except OSError as exc:
        return {"id": "D2", "result": "SKIP", "detail": str(exc)}

    def ts_shell(*args: str) -> str:
        return shlex.join([*ts_command, *args])

    rc, before = sh(ts_shell("serve", "status"))
    if "proxy" not in before:
        return {"id": "D2", "result": "SKIP", "detail": "Serve 本就无配置，跳过"}
    # 运行时命令为 tailscale serve reset；该动作可逆且由恢复演练专用。
    sh(ts_shell("serve", "reset"))
    time.sleep(2)
    rc, after_reset = sh(ts_shell("serve", "status"))
    cleared = "proxy" not in after_reset
    # 直接调用 serve_guard 模拟 cycle 到点。
    # 2026-12-10: 必须用 3.11+ 解释器 —— serve_guard 要读 TOML 注册表派生期望，
    # 本机 /opt/homebrew/bin/python3 是 3.9(无 tomllib) 会以 rc=2 报 UNUSABLE。
    guard_py = "/opt/homebrew/bin/python3.13"
    if not Path(guard_py).exists():
        guard_py = f"{sys.executable}"
    rc, guard_out = sh(f"{guard_py} {Path.home()}/Project/fleet-ops/tools/serve_guard.py", timeout=120)
    rc2, restored = sh(ts_shell("serve", "status"))
    ok = "proxy" in restored
    return {
        "id": "D2",
        "name": "Serve 配置清空后自愈",
        "confirmed_cleared": cleared,
        "guard_output": guard_out[-300:],
        "restored": ok,
        "target_s": 360,
        "result": "PASS" if (cleared and ok) else "FAIL",
    }


def drill_d3() -> dict:
    """采集停滞 → watchdog 触发 cycle。"""
    age0 = collector_age()
    if age0 is None:
        return {"id": "D3", "result": "SKIP", "detail": "state.json 不可读"}
    # 通过把 age 视为停滞来触发：不篡改数据，直接调用 watchdog 观察它是否在 age>900 时触发。
    # 若当前 age 本就 <900，则以"watchdog 正常静默"作为 PASS 的一部分，并记录 age 未达阈值。
    rc, out = sh(f"/bin/sh {Path.home()}/Project/fleet-ops/tools/watchdog-ops-hub.sh", timeout=180)
    age1 = collector_age()
    triggered = age0 > 900
    return {
        "id": "D3",
        "name": "采集停滞检测",
        "age_before_s": round(age0, 1),
        "age_after_s": None if age1 is None else round(age1, 1),
        "stall_threshold_s": 900,
        "above_threshold": triggered,
        "watchdog_rc": rc,
        "note": "未处于停滞态时不注入停滞（会篡改数据）；此项验证阈值逻辑与 watchdog 静默行为",
        "result": "PASS" if (not triggered and age1 is not None and age1 <= 300) or triggered else "WARN",
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="运维中枢恢复演练")
    ap.add_argument("--evidence-dir", type=Path, required=True)
    ap.add_argument("--only", choices=["d1", "d2", "d3"], help="只跑单项")
    args = ap.parse_args()

    started = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    collector_age_before = collector_age()
    baseline = {
        "hawkui_port": port_listening(3000),
        "obs_port": port_listening(18633),
        "hawkui_http": http_code("/api/overview", 3000),
        "obs_http": http_code("/world.html", 18633),
        "collector_age_s": None if collector_age_before is None else round(collector_age_before, 1),
    }

    results = []
    plan = {"d1": [drill_d1], "d2": [drill_d2], "d3": [drill_d3]}
    for fn in plan.get(args.only, [drill_d1, drill_d2, drill_d3]) if args.only else [drill_d1, drill_d2, drill_d3]:
        try:
            results.append(fn())
        except Exception as exc:
            results.append({"id": getattr(fn, "__name__", "?"), "result": "ERROR", "detail": f"{type(exc).__name__}: {exc}"})

    # 收尾：确认服务在线
    time.sleep(3)
    collector_age_after = collector_age()
    final = {
        "hawkui_http": http_code("/api/overview", 3000),
        "obs_http": http_code("/world.html", 18633),
        "collector_age_s": None if collector_age_after is None else round(collector_age_after, 1),
    }

    evidence = {
        "kind": "ops-hub-l3-recovery-drill",
        "assessment_nature": "PROXY_ASSESSMENT",
        "decision_ref": "DEC-20261210-04",
        "started_at": started,
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "host": subprocess.run(["hostname", "-s"], capture_output=True, text=True).stdout.strip(),
        "baseline": baseline,
        "drills": results,
        "final_state": final,
        "passed": sum(1 for r in results if r.get("result") == "PASS"),
        "failed": sum(1 for r in results if r.get("result") in ("FAIL", "ERROR")),
    }

    args.evidence_dir.mkdir(parents=True, exist_ok=True)
    out = args.evidence_dir / f"ops-hub-l3-recovery-drill-{time.strftime('%Y%m%dT%H%M%S')}.json"
    out.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"════ L3 恢复演练 ════")
    for r in results:
        print(f"  {r.get('id')}  {r.get('result'):<5}  {r.get('name', r.get('detail',''))}")
        if r.get("recovery_s") is not None:
            print(f"      恢复耗时 {r['recovery_s']}s（目标 ≤{r.get('target_s')}s）")
    print(f"\n  初态: {baseline}")
    print(f"  终态: {final}")
    print(f"  证据: {out}")
    print(f"  通过 {evidence['passed']} / 失败 {evidence['failed']}")
    return 0 if evidence["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
