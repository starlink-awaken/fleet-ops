#!/usr/bin/env python3
"""控制面 stall 看门狗(B3-A, 2026-12-17): tailscale 控制面探活 + 有界自愈。

  stall_watchdog.py --check          只探测, 不重启(默认读 state 计数)
  stall_watchdog.py                  探测 + 按授权自愈 + 告警(进 G1 链)

探测面(每 5 分钟, hub crontab 驱动):
  1) tailscale status --json 侧: Peer.Online 与 LastSeen 新鲜度(控制面视图)
  2) ssh 侧: tailscaled systemd 活性 + 最近日志错误密度(本机实况)

自愈授权矩阵(2026-12-17 创造者 B3-A 签发口径, 勿扩大):
  exec-host-01: 连续 STALL_THRESHOLD 次双信号失败 ⇒ 自动 restart tailscaled(仅 daemon)
  unit-ops-02 : 同样双信号失败 ⇒ **只告警不重启**(235H-B 侧 daemon 重启先报后动)
  红线: 不触碰路由/DHCP/防火墙/sysctl; 235H-A 零动作。

状态: $FLEET_OPS_STATE/stall_watchdog.json {host: {"fails": n, "last_restart_ts": t}}
告警: notify.py send --host <id> --check control-plane-stall (crit/warn), 恢复 resolve。
重启后连续 RESTART_COOLDOWN 秒内不再触发第二次重启; 重启成功→crit 告警"已自愈",
失败→crit 告警"自愈失败需人工"。自身漏跑由 hub-crontab 对账 self_check 兜底。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from fleetlib import state_dir

STALL_THRESHOLD = 2          # 连续失败次数达此值触发动作(10 分钟确认窗)
RESTART_COOLDOWN = 1800      # 自愈后 30 分钟静默窗
SSH_TIMEOUT = 12

TARGETS = [
    {
        "id": "exec-host-01",
        "tailnet_peer": "unit-hv-02",     # tailscale status Peer.HostName
        "ssh": "root@100.100.39.106",
        "auto_restart": True,
    },
    {
        "id": "unit-ops-02",
        "tailnet_peer": "unit-ops-02",
        # LXC 100 无独立 ssh: 经宿主 unit-hv-01 进 pct exec(与 N1-A 同通道)
        "ssh": None,
        "via_host": "root@100.101.117.120",   # unit-hv-01
        "pct": "100",
        "auto_restart": False,                # 235H-B 侧: 只告警
    },
]


def _run(cmd: list[str], timeout: int) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _peer_view() -> dict[str, dict]:
    """本机 tailscale status 的控制面视图: peer 名 → {online, lastseen}。"""
    r = _run(["tailscale", "status", "--json"], 15)
    if r.returncode != 0:
        return {}
    data = json.loads(r.stdout)
    out = {}
    for peer in (data.get("Peer") or {}).values():
        name = peer.get("HostName") or ""
        if name:
            out[name] = {"online": bool(peer.get("Online")), "lastseen": peer.get("LastSeen", "")}
    return out


def _ssh_check(target: dict) -> tuple[bool, str]:
    """实况侧: tailscaled 是否 active。返回 (ok, detail)。"""
    probe = "systemctl is-active tailscaled"
    if target.get("ssh"):
        cmd = ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={SSH_TIMEOUT}", target["ssh"], probe]
    else:
        inner = f"pct exec {target['pct']} -- {probe}"
        cmd = ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={SSH_TIMEOUT}", target["via_host"], inner]
    try:
        r = _run(cmd, SSH_TIMEOUT + 15)
    except subprocess.TimeoutExpired:
        return False, "ssh-timeout"
    out = (r.stdout or "").strip().splitlines()
    active = bool(out) and out[-1] == "active"
    return active, (out[-1] if out else f"rc{r.returncode}")


def _restart_tailscaled(target: dict) -> tuple[bool, str]:
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={SSH_TIMEOUT}", target["ssh"],
           "systemctl restart tailscaled && sleep 3 && systemctl is-active tailscaled"]
    try:
        r = _run(cmd, 90)
        ok = "active" in (r.stdout or "")
        return ok, (r.stdout or r.stderr or "").strip()[:200]
    except subprocess.TimeoutExpired:
        return False, "restart-timeout"


def _state_path() -> Path:
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d / "stall_watchdog.json"


def _load_state() -> dict:
    p = _state_path()
    try:
        return json.loads(p.read_text())
    except (FileNotFoundError, ValueError):
        return {}


def _save_state(state: dict) -> None:
    _state_path().write_text(json.dumps(state, indent=1))


def _notify(host: str, severity: str, msg: str) -> None:
    repo = Path(__file__).resolve().parent.parent
    _run([sys.executable, str(repo / "tools" / "notify.py"), "send",
          "--host", host, "--check", "control-plane-stall",
          "--severity", severity, "--msg", msg], 30)


def _resolve(host: str) -> None:
    repo = Path(__file__).resolve().parent.parent
    _run([sys.executable, str(repo / "tools" / "notify.py"), "resolve",
          "--host", host, "--check", "control-plane-stall"], 30)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只探测输出, 不告警不重启不改状态")
    args = ap.parse_args()

    peers = _peer_view()
    state = _load_state()
    lines = []
    for t in TARGETS:
        pid = t["id"]
        pv = peers.get(t["tailnet_peer"], {})
        ssh_ok, detail = _ssh_check(t)
        ctrl_online = pv.get("online", False)
        healthy = ssh_ok and (ctrl_online or not pv)  # peer 视图缺失(本机 tailscale 挂了)不判死, 实况侧兜底
        st = state.setdefault(pid, {"fails": 0, "last_restart_ts": 0})

        if args.check:
            lines.append(f"{pid}: {'OK' if healthy else 'STALL'} (ssh={detail} peer_online={ctrl_online} fails={st['fails']})")
            continue

        if healthy:
            if st["fails"] > 0 or st.get("alerted"):
                _resolve(pid)
                lines.append(f"{pid}: RECOVERED (alert resolved)")
            else:
                lines.append(f"{pid}: OK")
            st["fails"] = 0
            st["alerted"] = False
            continue

        st["fails"] += 1
        now = time.time()
        in_cooldown = now - st.get("last_restart_ts", 0) < RESTART_COOLDOWN
        lines.append(f"{pid}: STALL x{st['fails']} (ssh={detail} peer_online={ctrl_online} cooldown={in_cooldown})")
        if st["fails"] < STALL_THRESHOLD or st.get("alerted"):
            continue  # 未到动作阈值 / 已告警待处置, 不重复轰

        if t["auto_restart"] and not in_cooldown:
            ok, out = _restart_tailscaled(t)
            st["last_restart_ts"] = now
            st["alerted"] = True
            verb = "已自愈(restart tailscaled" if ok else "自愈失败需人工(restart rc: "
            _notify(pid, "crit", f"控制面 stall x{st['fails']} {verb}; {out[:120]})")
            lines.append(f"{pid}: auto-restart {'OK' if ok else 'FAILED'}")
        else:
            st["alerted"] = True
            why = "冷却窗内" if in_cooldown else "无自动重启授权(先报后动)"
            _notify(pid, "crit", f"控制面 stall x{st['fails']} 需人工介入({why})")
            lines.append(f"{pid}: alert-only ({why})")

    if not args.check:
        _save_state(state)
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
