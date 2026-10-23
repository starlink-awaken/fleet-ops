#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""采集器:对清单里每台机器跑同一段只读探针,写 state.json(SwiftBar 读它),可选触发告警。

  collect.py                 采集并写 state.json
  collect.py --notify        同时按阈值发送/恢复告警,并写 fleet-collect 心跳
  collect.py --only bot-02   只采集指定 id
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import heartbeat
import notify
from fleetlib import CONFIG, active, load_inventory, load_toml, local_config_dir, local_host_id, state_dir

# 只读探针。Linux 与 macOS 输出同一组 key=value。参数 v6 时额外测 IPv6 出站。
PROBE = r"""
os=$(uname -s)
echo "os=$os"
if [ "$os" = Linux ]; then
  echo "load1=$(cut -d' ' -f1 /proc/loadavg)"
  echo "cores=$(nproc)"
  echo "mem_total_kb=$(awk '/^MemTotal/{print $2}' /proc/meminfo)"
  echo "mem_avail_kb=$(awk '/^MemAvailable/{print $2}' /proc/meminfo)"
  echo "uptime_s=$(cut -d. -f1 /proc/uptime)"
  echo "disk_pct=$(df -P / | awk 'NR==2{gsub("%","",$5);print $5}')"
  echo "v6_addr=$(ip -6 addr show scope global -temporary -deprecated 2>/dev/null | awk '/inet6/{print $2; exit}' | cut -d/ -f1)"
else
  echo "load1=$(sysctl -n vm.loadavg | awk '{print $2}')"
  echo "cores=$(sysctl -n hw.ncpu)"
  echo "mem_free_pct=$(memory_pressure 2>/dev/null | awk '/free percentage/{gsub("%","",$5);print $5}')"
  boot=$(sysctl -n kern.boottime | sed 's/.*sec = \([0-9]*\).*/\1/')
  echo "uptime_s=$(( $(date +%s) - boot ))"
  echo "disk_pct=$(df -P /System/Volumes/Data | awk 'NR==2{gsub("%","",$5);print $5}')"
  echo "v6_addr=$(ifconfig | awk '/inet6 [23]/ && /secured/ {print $2; exit}')"
fi
for a in "$@"; do
  case "$a" in
    v6)
      if curl -6 -s --noproxy '*' --max-time 4 -o /dev/null https://ipv6.icanhazip.com; then echo v6_egress=1; else echo v6_egress=0; fi ;;
    egress)  # 实验网出口:TCP 连国内公共 DNS 的 53 端口(不依赖 DNS 解析,也不依赖 ICMP)
      if timeout 4 bash -c 'echo > /dev/tcp/223.5.5.5/53' 2>/dev/null; then echo egress=1; else echo egress=0; fi ;;
  esac
done
"""


def parse_probe(text: str) -> dict:
    raw = {}
    for line in text.splitlines():
        if "=" in line:
            k, _, v = line.partition("=")
            raw[k.strip()] = v.strip()

    def num(key):
        try:
            return float(raw[key])
        except (KeyError, ValueError):
            return None

    m: dict = {"os": raw.get("os", "?")}
    cores, load1 = num("cores"), num("load1")
    if cores and load1 is not None:
        m["load_per_core"] = round(load1 / cores, 2)
        m["load1"], m["cores"] = load1, int(cores)
    if num("mem_total_kb") and num("mem_avail_kb") is not None:
        m["mem_used_pct"] = round(100 * (1 - num("mem_avail_kb") / num("mem_total_kb")), 1)
    elif num("mem_free_pct") is not None:
        m["mem_used_pct"] = round(100 - num("mem_free_pct"), 1)
    if num("disk_pct") is not None:
        m["disk_used_pct"] = num("disk_pct")
    if num("uptime_s") is not None:
        m["uptime_s"] = int(num("uptime_s"))
    if raw.get("v6_addr"):
        m["v6_addr"] = raw["v6_addr"]  # 只留在本机 state.json,不入仓
    if "v6_egress" in raw:
        m["v6_egress"] = raw["v6_egress"] == "1"
    if "egress" in raw:
        m["egress"] = raw["egress"] == "1"
    return m


def breaches(metrics: dict, thr: dict, role: str | None = None) -> dict[str, tuple[str, str] | None]:
    """check -> (severity, 说明) 或 None(正常)。只评估探针里拿得到的指标。

    egress 只对 thresholds.toml 里 egress.alert_roles 列出的角色判定:实验网共用同一个上游,
    让每台都报警只会在断网时同时炸出一排;其余机器只在菜单里展示。
    """
    out: dict[str, tuple[str, str] | None] = {}
    if "egress" in metrics and role in thr.get("egress", {}).get("alert_roles", []):
        out["egress"] = None if metrics["egress"] else ("crit", "外网出口不通(上游随身 WiFi 掉线?)")
    for check, key, unit in (("disk", "disk_used_pct", "%"), ("mem", "mem_used_pct", "%"),
                             ("load", "load_per_core", "x")):
        if key not in metrics:
            continue
        t = thr[key if key != "load_per_core" else "load_per_core"]
        v = metrics[key]
        if v >= t["crit"]:
            out[check] = ("crit", f"{key}={v}{unit} (>= {t['crit']})")
        elif v >= t["warn"]:
            out[check] = ("warn", f"{key}={v}{unit} (>= {t['warn']})")
        else:
            out[check] = None
    return out


def ssh_name_resolves(name: str) -> bool:
    """本机 ssh 配置能否解析这个名字(解析不出来说明本机到它没有路由,不是它宕机)。"""
    try:
        out = subprocess.run(["ssh", "-G", name], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    for line in out.splitlines():
        if line.startswith("hostname "):
            return line.split(None, 1)[1].strip() != name
    return False


def watchdog_alias() -> str | None:
    """外部看门狗的 ssh 别名(本机私有配置 ~/.config/fleet-ops/watchdog);没配就不推。"""
    try:
        return (local_config_dir() / "watchdog").read_text().strip() or None
    except OSError:
        return None


def classify_failure(stderr_line: str) -> str:
    """ssh 失败分两类:拒绝/认证失败说明对端有响应,只是不能采集(noaccess);其余按宕机(down)。"""
    low = stderr_line.lower()
    if "connection refused" in low or "permission denied" in low or "host key verification failed" in low:
        return "noaccess"
    return "down"


def pick_ssh_name(h: dict, resolves=ssh_name_resolves) -> str | None:
    """同一台机器在不同主机上叫法不同(mbp / mbp-ts / infer-01):依次试 ssh_alias、id、aliases。"""
    candidates = [h.get("ssh_alias"), h["id"], *h.get("aliases", [])]
    for name in dict.fromkeys(c for c in candidates if c):
        if resolves(name):
            return name
    return None


def reach_severity(h: dict, state: str, thr: dict) -> str:
    """不可达的严重度:无法采集 < 常离线(optional)< 笔记本(mobile)< 常驻机器。"""
    r = thr["reach"]
    if state == "noaccess":
        return r["noaccess"]
    if h["status"] == "optional":
        return r["optional"]
    if h["zone"] == "mobile":
        return r["mobile"]
    return r["active"]


def probe_host(h: dict, me: str | None, want_v6: bool) -> dict:
    t0 = time.time()
    args = ["v6"] if want_v6 else []
    if h["zone"] == "lab":
        args.append("egress")
    if h["os"] == "windows" or h["status"] == "unregistered":
        return {"state": "skipped", "reason": f"{h['os']}/{h['status']}"}
    if h["id"] == me:
        cmd, label = ["sh", "-s", "--", *args], "local"
    else:
        name = pick_ssh_name(h)
        if name is None:
            return {"state": "skipped", "reason": "本机 ssh 配置无此主机(无路由,非宕机)"}
        cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", "-o", "StrictHostKeyChecking=yes",
               name, "sh", "-s", "--", *args]
        label = name
    try:
        r = subprocess.run(cmd, input=PROBE, capture_output=True, text=True, timeout=40)
    except subprocess.TimeoutExpired:
        return {"state": "down", "reason": f"{label}: 超时"}
    if r.returncode != 0 and "os=" not in r.stdout:
        err = r.stderr.strip().splitlines()[-1][:80] if r.stderr.strip() else f"rc={r.returncode}"
        return {"state": classify_failure(err), "reason": f"{label}: {err}"}
    return {"state": "up", "probe_ms": round((time.time() - t0) * 1000), **parse_probe(r.stdout)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--notify", action="store_true")
    ap.add_argument("--only", action="append", default=[])
    a = ap.parse_args()

    hosts = [h for h in load_inventory() if (not a.only or h["id"] in a.only)]
    thr = load_toml(CONFIG / "thresholds.toml")
    me = local_host_id()
    probed = [h for h in hosts if h["status"] in ("active", "optional")]
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda h: probe_host(h, me, h["zone"] in ("home", "mobile")), probed))

    try:
        prev_hosts = json.loads((state_dir() / "state.json").read_text()).get("hosts", {})
    except (OSError, ValueError):
        prev_hosts = {}

    state = {"ts": time.time(), "collector": me, "hosts": {}}
    for h, res in zip(probed, results):
        res["tier"], res["zone"], res["role"] = h["tier"], h["zone"], h["role"]
        # 连续失败计数:偶发超时不该立刻报警
        failing = res["state"] in ("down", "noaccess")
        res["fails"] = prev_hosts.get(h["id"], {}).get("fails", 0) + 1 if failing else 0
        if res["state"] == "up":
            res["breaches"] = {k: v[0] if v else None for k, v in breaches(res, thr, h['role']).items()}
        state["hosts"][h["id"]] = res

        if not a.notify:
            continue
        if res["state"] in ("down", "noaccess"):
            if res["fails"] >= thr["reach"]["confirm"]:
                sev = reach_severity(h, res["state"], thr)
                what = "不可达" if res["state"] == "down" else "无法采集(对端有响应)"
                notify.send(h["id"], "reach", sev, f"{what}(连续 {res['fails']} 次): {res['reason']}")
        elif res["state"] == "up":
            notify.resolve(h["id"], "reach")
            for check, br in breaches(res, thr, h['role']).items():
                if br:
                    notify.send(h["id"], check, br[0], br[1])
                else:
                    notify.resolve(h["id"], check)

    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / "state.tmp"
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2))
    tmp.replace(d / "state.json")
    if a.notify:
        rec = heartbeat.beat("fleet-collect")
        wd = watchdog_alias()
        if wd and not heartbeat.push(rec, wd):
            print(f"警告: 心跳推送到外部看门狗 {wd} 失败", file=sys.stderr)

    up = sum(r["state"] == "up" for r in results)
    down = [h["id"] for h, r in zip(probed, results) if r["state"] == "down"]
    skipped = sum(r["state"] == "skipped" for r in results)
    print(f"采集完成: up={up} down={down or 0} skipped={skipped}  -> {d / 'state.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
