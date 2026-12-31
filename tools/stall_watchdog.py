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

P1 升级断言(B3-A 第 2 项): 每轮顺带读 tailscaled 版本; 版本变化 ⇒ 当轮即做健康断言,
  失败进告警链(crit)、成功发 info 收口——把「fleet-ops 升级后无人回读」(12-08 根因①形态)
  变成事件驱动断言。升级动作本身不改(只加回读)。

状态: $FLEET_OPS_STATE/stall_watchdog.json {host: {"fails": n, "last_restart_ts": t}}
告警: notify.py send --host <id> --check control-plane-stall (crit/warn), 恢复 resolve。
重启后连续 RESTART_COOLDOWN 秒内不再触发第二次重启; 重启成功→crit 告警"已自愈",
失败→crit 告警"自愈失败需人工"。自身漏跑由 hub-crontab 对账 self_check 兜底。
"""
from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import sys
import time
from pathlib import Path

from fleetlib import state_dir
from tailscale_runtime import tailscale_command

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
        # tailnet_peer 必须是 tailscale Peer.HostName（台账 tailnet_name=genesis-obs-01），
        # 不是 access_name/unit id（unit-ops-02 是 genesis-obs-01 的 access_name，tailnet 里无此节点名，
        # 原配置使 pv 永远落空 {} ⇒ 双信号退化成纯 SSH 单信号，2026-12-31 实测修正）。
        "tailnet_peer": "genesis-obs-01",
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
    # 2026-12-31 修：hub crontab 未声明 PATH(cron 默认 /usr/bin:/bin)，裸 "tailscale" 在
    # macOS 上位于 /opt/homebrew/bin ⇒ 每 5 分钟 FileNotFoundError 崩掉整轮看门狗。
    # 统一走 tailscale_command 解析全路径/socket；CLI 缺失、超时、非 JSON 一律安全降级为空视图。
    cmd = tailscale_command("status", "--json", require_binary=False)
    if not cmd:
        return {}
    try:
        r = _run(cmd, 15)
    except (subprocess.TimeoutExpired, OSError):
        return {}
    if r.returncode != 0:
        return {}
    try:
        data = json.loads(r.stdout)
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    out = {}
    for peer in (data.get("Peer") or {}).values():
        name = peer.get("HostName") or ""
        if name:
            out[name] = {"online": bool(peer.get("Online")), "lastseen": peer.get("LastSeen", "")}
    return out


def _ssh_check(target: dict) -> tuple[bool, str, str]:
    """实况侧: tailscaled 是否 active + 版本。返回 (ok, detail, version)。"""
    # 第 3 行补 BackendState：systemctl is-active 只代表进程活着，NeedsLogin/NoState 时 daemon 仍 active。
    # 远端 python3 缺失时输出空串（不误判失败），读到非 Running 的明确状态则判不健康。
    probe = (
        "systemctl is-active tailscaled; tailscaled --version 2>/dev/null | head -1; "
        "timeout 8 tailscale status --json 2>/dev/null | "
        "python3 -c 'import sys,json; print(json.load(sys.stdin).get(\"BackendState\",\"\"))' 2>/dev/null || true"
    )
    if target.get("ssh"):
        cmd = ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={SSH_TIMEOUT}", target["ssh"], probe]
    else:
        # 必须用 shlex.quote 整体包住 probe：否则外层宿主 shell 按 ; 切分，
        # 只有第一条 systemctl 在 LXC 内跑，后续 tailscaled/tailscale 命令全跑到 PVE 宿主上
        # （2026-12-31 用 systemd-detect-virt 实测复现：容器输出 lxc、分号后输出宿主 none）。
        inner = f"pct exec {target['pct']} -- sh -c {shlex.quote(probe)}"
        cmd = ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={SSH_TIMEOUT}", target["via_host"], inner]
    try:
        r = _run(cmd, SSH_TIMEOUT + 15)
    except subprocess.TimeoutExpired:
        return False, "ssh-timeout", ""
    except OSError as exc:
        return False, f"ssh-err:{type(exc).__name__}", ""
    lines = (r.stdout or "").strip().splitlines()
    active_svc = bool(lines) and lines[0].strip() == "active"
    version = lines[1].strip() if len(lines) > 1 else ""
    bs = lines[2].strip() if len(lines) > 2 else ""
    active = active_svc and (bs in ("", "Running"))
    detail = lines[0].strip() if lines else f"rc{r.returncode}"
    if bs and bs != "Running":
        detail = f"{detail} BackendState={bs}"
    return active, detail, version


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


def _notify(host: str, severity: str, msg: str) -> str:
    repo = Path(__file__).resolve().parent.parent
    r = _run([sys.executable, str(repo / "tools" / "notify.py"), "send",
              "--host", host, "--check", "control-plane-stall",
              "--severity", severity, "--msg", msg], 30)
    # 不吞投递结果(hub-crontab 注释点名的旧反模式): 失败必须在 cron 日志留痕。
    # 注意 rc1 常见形态 = 告警已写入状态面、仅 push 最后一跳失败(G1 已定性), 故 stdout JSON 一并留痕。
    if r.returncode != 0:
        return f"NOTIFY rc{r.returncode} {((r.stdout or '') + (r.stderr or '')).strip()[:150]}"
    tail = (r.stdout or "").strip().splitlines()
    return tail[-1][:160] if tail else "NOTIFY-EMPTY"


def _resolve(host: str) -> None:
    repo = Path(__file__).resolve().parent.parent
    _run([sys.executable, str(repo / "tools" / "notify.py"), "resolve",
          "--host", host, "--check", "control-plane-stall"], 30)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只探测输出, 不告警不重启不改状态")
    ap.add_argument("--targets", help="可选: JSON 覆盖 TARGETS(测试/扩展用)")
    args = ap.parse_args()

    targets = TARGETS
    if args.targets:
        targets = json.loads(Path(args.targets).read_text())

    peers = _peer_view()
    state = _load_state()
    lines = []
    for t in targets:
        pid = t["id"]
        pv = peers.get(t["tailnet_peer"], {})
        ssh_ok, detail, ver = _ssh_check(t)
        ctrl_online = pv.get("online", False)
        healthy = ssh_ok and (ctrl_online or not pv)  # peer 视图缺失(本机 tailscale 挂了)不判死, 实况侧兜底
        st = state.setdefault(pid, {"fails": 0, "last_restart_ts": 0})
        prev_ver = st.get("version", "")

        if args.check:
            lines.append(f"{pid}: {'OK' if healthy else 'STALL'} (ssh={detail} ver={ver or '-'} peer_online={ctrl_online} fails={st['fails']})")
            continue

        # P1 升级断言(B3-A 第 2 项): 有基线且版本漂移 ⇒ 当轮回读, 结果进告警链
        if ver and prev_ver and ver != prev_ver:
            if healthy:
                _notify(pid, "info", f"tailscale 升级回读通过: {prev_ver} → {ver}, 控制面 healthy")
                lines.append(f"{pid}: UPGRADE-ASSERT ok ({prev_ver}→{ver})")
            else:
                _notify(pid, "crit", f"tailscale 升级后断言失败: {prev_ver}→{ver} ssh={detail} "
                       f"peer_online={ctrl_online} ⇒ 疑似 12-08 型 stall, 需人工")
                lines.append(f"{pid}: UPGRADE-ASSERT FAIL ({prev_ver}→{ver})")
        if ver:
            st["version"] = ver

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
            nres = _notify(pid, "crit", f"控制面 stall x{st['fails']} {verb}; {out[:120]})")
            lines.append(f"{pid}: auto-restart {'OK' if ok else 'FAILED'} | {nres}")
        else:
            st["alerted"] = True
            why = "冷却窗内" if in_cooldown else "无自动重启授权(先报后动)"
            nres = _notify(pid, "crit", f"控制面 stall x{st['fails']} 需人工介入({why})")
            lines.append(f"{pid}: alert-only ({why}) | {nres}")

    if not args.check:
        _save_state(state)
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
