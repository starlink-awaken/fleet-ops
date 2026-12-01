#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""无标签物理机柜寻机工具：通过风扇拉满、网口 LED 闪烁或语音播报快速定位实物主机。

用法:
  identify_node.py --list
  identify_node.py unit-bot-01 [--seconds 12] [--mode auto|fan|led|say] [--dry-run]
"""
from __future__ import annotations

import argparse
import shlex
import subprocess
import sys

from fleetlib import load_inventory


def _lab_physical_hosts(hosts: list[dict]) -> list[dict]:
    """筛选实验网在役物理/宿主机（排除虚拟 guest）。"""
    out = []
    for h in hosts:
        if h.get("zone") != "lab" or h.get("status") != "active":
            continue
        if str(h.get("access_name", "")).startswith("unit-vm-") or str(h["id"]).startswith("vm-"):
            continue
        out.append(h)
    return sorted(out, key=lambda x: str(x.get("access_name") or x["id"]))


def _resolve_host(hosts: list[dict], query: str) -> dict | None:
    q = query.strip().lower()
    for h in hosts:
        candidates = [h["id"], h.get("access_name", ""), h.get("ssh_alias", ""), *h.get("aliases", [])]
        if any(str(c).strip().lower() == q for c in candidates if c):
            return h
    return None


def _ssh_target(h: dict) -> str:
    return str(h.get("access_name") or h.get("ssh_alias") or h["id"])


def _build_macos_script(spoken_name: str, seconds: int, mode: str) -> tuple[str, str]:
    if mode in ("fan", "led"):
        raise ValueError(f"macOS 节点不支持 --mode {mode}，请使用 --mode auto 或 --mode say")
    repeats = max(1, min(6, seconds // 4 or 3))
    quoted = shlex.quote(f"我是 {spoken_name}")
    script = (
        f"for _i in $(seq 1 {repeats}); do "
        f"say -v Tingting {quoted} 2>/dev/null || say {shlex.quote('I am ' + spoken_name)}; "
        f"sleep 1.5; "
        f"done"
    )
    return f"macOS 语音播报 {repeats} 次", script


def _build_linux_script(seconds: int, mode: str) -> tuple[str, str]:
    if mode == "say":
        raise ValueError("Linux 无头节点暂不支持 --mode say，请使用 --mode auto|fan|led")
    script = f'''#!/usr/bin/env bash
set -euo pipefail
export PATH="/usr/local/sbin:/usr/sbin:/sbin:/usr/local/bin:/usr/bin:/bin:$PATH"
SEC={int(seconds)}
MODE={shlex.quote(mode)}

IFACE="$(ip -4 route show 192.168.77.0/24 2>/dev/null | awk '{{for(i=1;i<=NF;i++) if($i=="dev") {{print $(i+1); exit}}}}')"
if [ -z "$IFACE" ]; then
    IFACE="$(ip -4 route show default 2>/dev/null | awk '{{for(i=1;i<=NF;i++) if($i=="dev") {{print $(i+1); exit}}}}')"
fi
PHYS_IFACE="$IFACE"
if [ -n "$IFACE" ] && [ -d "/sys/class/net/$IFACE/brif" ]; then
    PHYS_IFACE=""
    for p in /sys/class/net/"$IFACE"/brif/*; do
        [ -e "$p" ] || continue
        b="$(basename "$p")"
        case "$b" in
            tap*|fw*|veth*) continue ;;
        esac
        if [ "$(cat "/sys/class/net/$b/operstate" 2>/dev/null || true)" = "up" ]; then
            PHYS_IFACE="$b"
            break
        fi
        [ -z "$PHYS_IFACE" ] && PHYS_IFACE="$b"
    done
fi

FAN_MANUAL="$(ls /sys/devices/platform/applesmc*/fan1_manual 2>/dev/null | head -n1 || true)"
ETHTOOL_BIN="$(command -v ethtool || true)"
RUN_FAN=0
RUN_LED=0

case "$MODE" in
    fan)
        [ -n "$FAN_MANUAL" ] || {{ echo "ERROR: 未检测到 applesmc 风扇接口" >&2; exit 2; }}
        RUN_FAN=1
        ;;
    led)
        [ -n "$ETHTOOL_BIN" ] || {{ echo "ERROR: 未安装 ethtool" >&2; exit 2; }}
        [ -n "$PHYS_IFACE" ] || {{ echo "ERROR: 未解析到物理网口" >&2; exit 2; }}
        RUN_LED=1
        ;;
    auto)
        [ -n "$FAN_MANUAL" ] && RUN_FAN=1
        [ -n "$ETHTOOL_BIN" ] && [ -n "$PHYS_IFACE" ] && RUN_LED=1
        ;;
esac

if [ "$RUN_FAN" -eq 0 ] && [ "$RUN_LED" -eq 0 ]; then
    echo "ERROR: 当前主机既无 applesmc 风扇接口，也缺少可用的 ethtool/物理网口" >&2
    exit 2
fi

if [ "$(id -u)" -ne 0 ]; then
    SUDO="sudo -n"
    if ! sudo -n true >/dev/null 2>&1; then
        echo "ERROR: 当前 SSH 用户 ($(whoami)) 无免密 sudo，请在目标机人工授权后执行 ethtool -p $PHYS_IFACE $SEC" >&2
        exit 3
    fi
else
    SUDO=""
fi

restore_fan() {{
    if [ -n "$FAN_MANUAL" ] && [ -w "$FAN_MANUAL" ]; then
        echo 0 > "$FAN_MANUAL" 2>/dev/null || true
    elif [ -n "$FAN_MANUAL" ] && [ -n "$SUDO" ]; then
        echo 0 | $SUDO tee "$FAN_MANUAL" >/dev/null 2>&1 || true
    fi
}}
trap restore_fan EXIT INT TERM

LED_PID=""
if [ "$RUN_LED" -eq 1 ]; then
    echo ">>> 闪烁物理网口 $PHYS_IFACE 指示灯 ${{SEC}}s (iface=$IFACE)..."
    $SUDO "$ETHTOOL_BIN" -p "$PHYS_IFACE" "$SEC" &
    LED_PID=$!
fi

if [ "$RUN_FAN" -eq 1 ]; then
    FAN_DIR="$(dirname "$FAN_MANUAL")"
    MAX_RPM="$(cat "$FAN_DIR/fan1_max")"
    echo ">>> 拉满 applesmc 风扇至 ${{MAX_RPM}} RPM 持续 ${{SEC}}s..."
    echo 1 > "$FAN_MANUAL"
    echo "$MAX_RPM" > "$FAN_DIR/fan1_output"
    sleep "$SEC"
    restore_fan
    echo ">>> 风扇已恢复自动温控 (fan1_manual=0)。"
elif [ -n "$LED_PID" ]; then
    wait "$LED_PID"
    LED_PID=""
fi

if [ -n "$LED_PID" ]; then
    wait "$LED_PID" || true
fi
echo "DONE host=$(hostname) phys_iface=$PHYS_IFACE fan=$RUN_FAN led=$RUN_LED"
'''
    desc = f"Linux 寻机 (mode={mode}, 持续 {seconds}s：有 applesmc 则拉满风扇，有 ethtool 则闪烁物理网口 LED)"
    return desc, script


def cmd_list(hosts: list[dict]) -> int:
    rows = _lab_physical_hosts(hosts)
    print(f"{'ACCESS_NAME':14s} {'ID':14s} {'ROLE':10s} {'LAN_IP':16s} {'TAILNET_IP':16s} {'MAC'}")
    print("-" * 92)
    for h in rows:
        print(
            f"{str(h.get('access_name') or ''):14s} "
            f"{str(h['id']):14s} "
            f"{str(h.get('role') or ''):10s} "
            f"{str(h.get('lan_ip') or '-'):16s} "
            f"{str(h.get('tailnet_ip') or '-'):16s} "
            f"{str(h.get('wol_mac') or '-')}"
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="物理机柜寻机定位工具（风扇/闪灯/语音）")
    parser.add_argument("target", nargs="?", help="节点名（access_name / id / aliases，例如 unit-bot-01 或 bot-01）")
    parser.add_argument("--list", action="store_true", help="列出所有单位物理主机及 MAC/IP 对照")
    parser.add_argument("--seconds", type=int, default=12, help="持续定位秒数（默认 12，范围 1..60）")
    parser.add_argument("--mode", choices=("auto", "fan", "led", "say"), default="auto", help="定位方式（默认 auto）")
    parser.add_argument("--dry-run", action="store_true", help="只打印计划执行的命令，不触发硬件动作")
    args = parser.parse_args(argv)

    hosts = load_inventory()
    if args.list:
        return cmd_list(hosts)

    if not args.target:
        parser.error("请指定目标节点，或传 --list 查看全部物理节点")

    if not 1 <= args.seconds <= 60:
        parser.error("--seconds 必须在 1..60 之间")

    h = _resolve_host(hosts, args.target)
    if not h:
        print(f"ERROR: 未在清单中找到节点 {args.target!r}", file=sys.stderr)
        return 1

    if h.get("status") != "active" or h.get("os") in ("windows", "unknown") or (not h.get("ssh_user") and h.get("reach") != "tailnet"):
        print(f"ERROR: 节点 {h['id']} ({h.get('access_name')}) 当前不支持 SSH 自动化定位", file=sys.stderr)
        return 1

    target = _ssh_target(h)
    name = str(h.get("access_name") or h["id"])
    try:
        if h.get("os") == "macos":
            desc, script = _build_macos_script(name, args.seconds, args.mode)
        else:
            desc, script = _build_linux_script(args.seconds, args.mode)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if args.dry_run:
        print(f"[DRY-RUN] target={target} (id={h['id']}, os={h.get('os')}, lan={h.get('lan_ip', '-')}, tailnet={h.get('tailnet_ip', '-')})")
        print(f"[DRY-RUN] action={desc}")
        print("--- remote script ---")
        print(script.strip())
        return 0

    ssh_cmd = ["ssh", "-o", "ConnectTimeout=8", "-o", "BatchMode=yes", target]
    if h.get("os") == "macos":
        res = subprocess.run([*ssh_cmd, script], timeout=args.seconds + 30)
    else:
        res = subprocess.run([*ssh_cmd, "bash -s"], input=script, text=True, timeout=args.seconds + 30)
    return res.returncode


if __name__ == "__main__":
    raise SystemExit(main())
