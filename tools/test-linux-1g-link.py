#!/usr/bin/env python3
"""test-linux-1g-link.py — 2.5G/10G 网卡临时降 1G 丢包隔离测试（自动恢复 + 独立看门狗兜底）。

适用：网卡链路保持 UP 在 2500Mb/s（或 10000Mb/s）Full Duplex，但 TCP SYN 偶发无应答/重传
（`time_connect=0` 超时或需 ~1s 重传），OS 层无错包、conntrack/iptables/ARP 均正常——用于区分
2.5G 物理信号裕量问题与上游网关/交换策略问题。

安全边界：
- 只做临时 `ethtool -s <iface> autoneg off speed 1000 duplex full`，测试后【总是恢复原 Autonegotiate/Speed】；
- 另起独立会话的 Python 看门狗进程，即使本脚本被杀/SSH 断开，看门狗也会在 (hold + 60s) 后检查恢复标记，
  若尚未恢复则兜底恢复原设置；
- 不改持久化配置（不写 netplan/NetworkManager/udev），不改路由与防火墙；
- `--dry-run` 只读打印当前协商信息与基线 TCP 探测统计，绝不改网卡设置。

用法（目标 Linux 机器上）：
  sudo python3 test-linux-1g-link.py --iface enp171s0 --hold 40
  python3 test-linux-1g-link.py --iface enp171s0 --dry-run
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

WATCHDOG_CODE = r'''
import os, re, subprocess, sys, time
hold_plus, flag_path, ethtool_bin, iface, orig_auto, orig_speed = sys.argv[1:]
deadline = time.monotonic() + float(hold_plus)
while time.monotonic() < deadline:
    if os.path.exists(flag_path):
        sys.exit(0)
    time.sleep(min(0.2, max(0.05, deadline - time.monotonic())))
if os.path.exists(flag_path):
    sys.exit(0)
args = [ethtool_bin, "-s", iface, "autoneg", orig_auto]
num = re.sub(r"[^0-9]", "", str(orig_speed))
if orig_auto == "off" and num:
    args += ["speed", num, "duplex", "full"]
subprocess.run(args, timeout=15, stdin=subprocess.DEVNULL)
open(flag_path, "w").write("watchdog-restored\n")
'''


def run_ethtool(ethtool_bin: str, args: list[str], timeout: int = 15) -> str:
    r = subprocess.run([ethtool_bin, *args], capture_output=True, text=True,
                       timeout=timeout, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise RuntimeError(f"ethtool {' '.join(args)} rc={r.returncode}: {(r.stderr or r.stdout)[:160]}")
    return r.stdout


def parse_link_settings(text: str) -> dict:
    def grab(key):
        m = re.search(rf"^\s*{re.escape(key)}:\s*(\S+)", text, re.M)
        return m.group(1) if m else ""
    return {
        "speed": grab("Speed"),
        "duplex": grab("Duplex"),
        "autoneg": grab("Auto-negotiation"),
        "link": grab("Link detected"),
    }


def restore_settings(ethtool_bin: str, iface: str, orig_auto: str, orig_speed: str) -> None:
    args = ["-s", iface, "autoneg", orig_auto]
    num = re.sub(r"[^0-9]", "", str(orig_speed))
    if orig_auto == "off" and num:
        args += ["speed", num, "duplex", "full"]
    run_ethtool(ethtool_bin, args, timeout=15)


def probe_window(host: str, port: int, duration_s: float, timeout_s: float = 2.0) -> dict:
    times = []
    fails = 0
    end_at = time.monotonic() + max(0.05, duration_s)
    while True:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout_s)
        t0 = time.monotonic()
        try:
            s.connect((host, port))
            times.append(round((time.monotonic() - t0) * 1000, 1))
        except OSError:
            fails += 1
        finally:
            s.close()
        time.sleep(0.05)
        if time.monotonic() >= end_at:
            break
    count = len(times) + fails
    return {
        "ok": len(times), "fail": fails, "total": count,
        "success_pct": round(100.0 * len(times) / max(1, count), 1),
        "avg_ms": round(sum(times) / len(times), 1) if times else None,
        "max_ms": max(times) if times else None,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--iface", required=True, help="网卡名，如 enp171s0")
    ap.add_argument("--hold", type=float, default=40.0, help="1G 下采样窗口秒数（默认 40）")
    ap.add_argument("--baseline-sec", type=float, default=5.0, help="基线采样秒数（默认 5）")
    ap.add_argument("--probe-host", default=None, help="TCP 探测目标 IP（默认取本机默认路由网关）")
    ap.add_argument("--probe-port", type=int, default=443, help="TCP 探测目标端口（默认 443）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--ethtool-bin", default=None, help="指定 ethtool 路径（测试注入用）")
    ap.add_argument("--backup-root", default="/var/backups")
    args = ap.parse_args()

    ethtool_bin = args.ethtool_bin or shutil.which("ethtool") or "ethtool"
    using_custom_tool = args.ethtool_bin is not None

    if not using_custom_tool and sys.platform != "linux":
        print("本工具仅用于 Linux 网卡", file=sys.stderr)
        return 2
    if not using_custom_tool and hasattr(os, "geteuid") and os.geteuid() != 0 and not args.dry_run:
        print("正式测试需 root 执行（只读基线请加 --dry-run）", file=sys.stderr)
        return 2

    orig_text = run_ethtool(ethtool_bin, [args.iface])
    orig = parse_link_settings(orig_text)
    if orig["autoneg"] not in ("on", "off"):
        print(f"读不到当前 Auto-negotiation 状态: {orig}", file=sys.stderr)
        return 2
    _sm = re.fullmatch(r"(\d+)Mb/s", orig["speed"])
    orig_speed_num = int(_sm.group(1)) if _sm else 0
    if orig_speed_num <= 1000:
        print(f"当前 Speed={orig['speed']} 已是 ≤1G，无需降速对照（未做任何变更）")
        return 2

    probe_host = args.probe_host
    if not probe_host:
        r = subprocess.run(["ip", "route", "show", "default"], capture_output=True, text=True, timeout=5)
        m = re.search(r"\bvia\s+(\d+\.\d+\.\d+\.\d+)", r.stdout)
        probe_host = m.group(1) if m else "192.168.77.1"

    if args.dry_run:
        base = probe_window(probe_host, args.probe_port, args.baseline_sec)
        print(json.dumps({"mode": "dry-run", "iface": args.iface, "current": orig,
                          "probe_target": f"{probe_host}:{args.probe_port}", "baseline": base,
                          "note": "dry-run 未修改任何网卡设置"}, ensure_ascii=False, indent=2))
        return 0

    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    bdir = Path(args.backup_root) / f"nic-1g-test-{stamp}"
    bdir.mkdir(parents=True, exist_ok=False)
    (bdir / "ethtool.before.txt").write_text(orig_text, encoding="utf-8")

    base_stats = probe_window(probe_host, args.probe_port, args.baseline_sec)
    flag_file = bdir / "restored.flag"
    wd_timeout = args.hold + 60
    wd = subprocess.Popen(
        [sys.executable, "-c", WATCHDOG_CODE, str(wd_timeout), str(flag_file), ethtool_bin,
         args.iface, orig["autoneg"], orig["speed"]],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )

    out = {
        "iface": args.iface, "probe_target": f"{probe_host}:{args.probe_port}",
        "original": orig, "baseline": base_stats, "backup_dir": str(bdir),
        "restored": False, "watchdog_fallback": False,
    }
    try:
        run_ethtool(ethtool_bin, ["-s", args.iface, "autoneg", "off", "speed", "1000", "duplex", "full"])
        up_ok = False
        for _ in range(15):
            cur = parse_link_settings(run_ethtool(ethtool_bin, [args.iface]))
            if cur["link"] == "yes" and cur["speed"] == "1000Mb/s":
                up_ok = True
                break
            time.sleep(0.05 if using_custom_tool else 1.0)
        if not up_ok:
            out["error"] = "1G 模式 15 秒内未 Link Up，已立即恢复原设置"
        else:
            out["test_1g"] = probe_window(probe_host, args.probe_port, args.hold)
    finally:
        if not flag_file.exists():
            try:
                restore_settings(ethtool_bin, args.iface, orig["autoneg"], orig["speed"])
            except Exception as exc:
                out["restore_error"] = str(exc)[:120]
            flag_file.write_text("main-restored\n")
        try:
            wd.wait(timeout=10)
        except subprocess.TimeoutExpired:
            wd.kill()
            wd.wait(timeout=5)
        after = parse_link_settings(run_ethtool(ethtool_bin, [args.iface]))
        out["after_restore"] = after
        out["watchdog_fallback"] = (flag_file.read_text().strip() == "watchdog-restored") if flag_file.exists() else False
        out["restored"] = (
            after["link"] == "yes" and after["autoneg"] == orig["autoneg"]
            and (orig["autoneg"] == "on" or after["speed"] == orig["speed"])
        )

    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out.get("restored") and not out.get("error") else 1


if __name__ == "__main__":
    sys.exit(main())
