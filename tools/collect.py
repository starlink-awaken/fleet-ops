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
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import heartbeat
import notify
from fleetlib import CONFIG, REPO, active, load_inventory, load_toml, local_config_dir, local_host_id, state_dir

sys.path.insert(0, str(REPO))
from hawkui.observation import host_observed_at

# ---- 2026-11-04 配置化: 指标注册表 + 采集片段目录 ----
METRICS_CFG = load_toml(CONFIG / "metrics.toml").get("metrics", {})


def _load_extra_probes() -> str:
    """probes.d/*.sh 片段(排除 _ 开头模板), 随 PROBE 一起经 stdin 推到远端 —— 远端零部署。
    片段约定见 probes.d/_template.sh: 只输出 key=value, POSIX sh, 自行分平台。"""
    import glob
    parts = []
    for path in sorted(glob.glob(str(CONFIG.parent / "probes.d" / "*.sh"))):
        name = os.path.basename(path)
        if name.startswith("_"):
            continue
        try:
            body = open(path).read().strip()
        except OSError:
            continue
        parts.append(f"# --- probes.d/{name} ---\n{body}")
    return "\n".join(parts)


EXTRA_PROBES = _load_extra_probes()

# 只读探针。Linux 与 macOS 输出同一组 key=value。参数 v6 时额外测 IPv6 出站。
# 2026-11-04 扩展: cpu_pct/swap_pct/net 字节/温度。全程 POSIX sh(远端可能是 dash);
# macOS 分支用绝对路径 —— 本机 PATH 里 ~/.local/bin 的 procs 会遮蔽 top(launchd PATH 同序)。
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
  # CPU%: 单次 /proc/stat 是开机以来均值,必须探针内两次采样差分
  read_cpu() { awk '/^cpu /{print $2+$3+$4+$5+$6+$7+$8, $2+$3+$4+$6+$7+$8}' /proc/stat; }
  set -- $(read_cpu); _t1=$1; _b1=$2; sleep 1; set -- $(read_cpu); _t2=$1; _b2=$2
  echo "cpu_pct=$(awk -v t1=$_t1 -v b1=$_b1 -v t2=$_t2 -v b2=$_b2 'BEGIN{d=t2-t1; if(d>0) printf "%.1f", 100*(b2-b1)/d}')"
  echo "swap_pct=$(awk '/^SwapTotal/{t=$2}/^SwapFree/{f=$2}END{if(t+0>0) printf "%.1f", 100*(t-f)/t}' /proc/meminfo)"
  awk 'NR>2 && $1!="lo:"{rx+=$2; tx+=$10} END{print "net_rx_bytes="rx; print "net_tx_bytes="tx}' /proc/net/dev
  # sensors -u 纯 ASCII 输出,未装 lm-sensors 则留空(插件容错)
  # 温度取 temp*_input 的中位数: um870(Mac硬件跑PVE, applesmc)的 TC0G=99/103 是
  # Tjmax 阈值类读数非当前温度, "取最大值"会被它主导; 中位数对单点极值鲁棒。
  # 注意: sensors -u 的键行带缩进, 不能用 ^ 锚定(实测踩过)
  echo "temp_c=$(sensors -u 2>/dev/null | awk -F'[: ]+' '/temp[0-9]+_input:/{v=$NF+0; if(v>0 && v<120) print v}' | sort -n | awk '{a[NR]=$1} END{if(NR>0) printf "%.0f", (NR%2)? a[int(NR/2)+1] : (a[NR/2]+a[NR/2+1])/2}')"
else
  echo "load1=$(sysctl -n vm.loadavg | awk '{print $2}')"
  echo "cores=$(sysctl -n hw.ncpu)"
  echo "mem_free_pct=$(memory_pressure 2>/dev/null | awk '/free percentage/{gsub("%","",$5);print $5}')"
  # kern.boottime includes sec and usec; capture only the leading epoch seconds.
  if boot_time=$(sysctl -n kern.boottime 2>/dev/null) && now=$(date +%s); then
    boot=$(printf '%s\n' "$boot_time" | sed -nE 's/^[{][[:blank:]]*sec[[:blank:]]*=[[:blank:]]*([1-9][0-9]{0,11})[[:blank:]]*,[[:blank:]]*usec[[:blank:]]*=[[:blank:]]*[0-9]{1,6}[[:blank:]]*[}].*$/\1/p')
    case "$now" in
      ''|0*|*[!0-9]*) ;;
      *)
        if [ -n "$boot" ] && [ "$boot" -le "$now" ] 2>/dev/null; then
          printf 'uptime_s=%s\n' "$((now - boot))"
        fi ;;
    esac
  fi
  echo "disk_pct=$(df -P /System/Volumes/Data | awk 'NR==2{gsub("%","",$5);print $5}')"
  echo "v6_addr=$(ifconfig | awk '/inet6 [23]/ && /secured/ {print $2; exit}')"
  # top 第一采样是开机均值,-l 2 取末行;-s 1 即差分间隔
  echo "cpu_pct=$(/usr/bin/top -l 2 -n 0 -s 1 | awk '/^CPU usage/{l=$0} END{n=split(l,f,", "); idle=100; for(i=1;i<=n;i++) if(f[i] ~ /idle/){gsub(/[^0-9.]/,"",f[i]); idle=f[i]+0} printf "%.1f", 100-idle}')"
  echo "swap_pct=$(sysctl -n vm.swapusage | awk -F'[= ]+' '{for(i=1;i<=NF;i++){if($i=="used")u=$(i+1); if($i=="total")t=$(i+1)}} END{gsub(/M/,"",u);gsub(/M/,"",t); if(t+0>0) printf "%.1f", 100*u/t; else printf "0.0"}')"
  # 只统计 <Link#> 行,否则每接口多地址行重复计数
  /usr/sbin/netstat -ib | awk '$3 ~ /^<Link/ && $1!="lo0"{rx+=$7; tx+=$10} END{print "net_rx_bytes="rx; print "net_tx_bytes="tx}'
  echo "temp_c="
fi
for a in "$@"; do
  case "$a" in
    v6)
      if curl -6 -s --noproxy '*' --max-time 4 -o /dev/null https://ipv6.icanhazip.com; then echo v6_egress=1; else echo v6_egress=0; fi ;;
    egress)  # 实验网出口:TCP 连国内公共 DNS 的 53 端口(不依赖 DNS 解析,也不依赖 ICMP)
      if [ "$os" = Darwin ]; then
        if /usr/bin/nc -z -G 4 223.5.5.5 53 >/dev/null 2>&1; then echo egress=1; else echo egress=0; fi
      elif timeout 4 bash -c 'echo > /dev/tcp/223.5.5.5/53' 2>/dev/null; then echo egress=1; else echo egress=0; fi
      # 当前出口路径(2026-11-10 出口冗余方案): 主路 77.1 / 备路 overlay 77.31 —— 路径变化可见
      _via=$(ip route get 223.5.5.5 2>/dev/null | sed -n 's/.* via \([0-9.]*\) .*/\1/p' | head -1); echo "egress_via=${_via:-direct}" ;;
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
    # 2026-11-04 扩展指标
    if num("cpu_pct") is not None:
        m["cpu_used_pct"] = num("cpu_pct")
    if num("swap_pct") is not None:
        m["swap_used_pct"] = num("swap_pct")
    if num("temp_c") is not None:
        m["temp_c"] = int(num("temp_c"))
    rx, tx = num("net_rx_bytes"), num("net_tx_bytes")
    if rx is not None and tx is not None:  # 计数器成对才写,速率由 collect 端差分
        m["net_rx_bytes"], m["net_tx_bytes"] = int(rx), int(tx)
    # 注册表驱动兜底: probes.d 片段产出的指标按 config/metrics.toml 的 type 转换
    # (基础指标上方已显式解析,这里的键不会重叠 —— 显式优先)
    for key, cfg in METRICS_CFG.items():
        if key in m or key not in raw:
            continue
        t = cfg.get("type", "float")
        v = num(key)
        if v is None and t == "text":
            if raw[key]:
                m[key] = raw[key]
        elif v is not None:
            m[key] = int(v) if t == "int" else v
    return m


def breaches(metrics: dict, thr: dict, role: str | None = None, host: str | None = None) -> dict[str, tuple[str, str] | None]:
    """check -> (severity, 说明) 或 None(正常)。只评估探针里拿得到的指标。

    egress 只对 thresholds.toml 里 egress.alert_roles(按角色)/alert_hosts(按机器,2026-11-09 加:
    bot-01 是实验网事实网关但 role=worker, 按 role 放行会殃及全 bot 队列同时推送) 列出的机器判定:
    实验网共用同一个上游, 让每台都报警只会在断网时同时炸出一排;其余机器只在菜单里展示。
    """
    out: dict[str, tuple[str, str] | None] = {}
    eg = thr.get("egress", {})
    if "egress" in metrics and (role in eg.get("alert_roles", []) or host in eg.get("alert_hosts", [])):
        out["egress"] = None if metrics["egress"] else ("crit", "外网出口不通(上游随身 WiFi 掉线?)")
    # 出口冗余方案(2026-11-10): egress_via 报告非主路网关 = 正在备路运行 —— 路径变化要有人知道
    via = metrics.get("egress_via")
    pgw = eg.get("primary_gw")
    if via and pgw and via not in (pgw, "direct"):
        out["egress_backup_active"] = ("warn", f"运行在备路(egress via {via}, 主路 {pgw} 故障或演练中)")
    for check, key, unit in (("disk", "disk_used_pct", "%"), ("mem", "mem_used_pct", "%"),
                             ("load", "load_per_core", "x"),
                             ("cpu", "cpu_used_pct", "%"), ("temp", "temp_c", "°C"),
                             ("swap", "swap_used_pct", "%"),
                             ("sshbrute", "sshbrute_10m", "次")):
        if key not in metrics:
            continue
        # 阈值组缺失不该让整个采集器崩(thresholds.toml 是可编辑的, 有人删掉一组就炸全队)。
        t = thr.get(key)
        if not t:
            continue
        v = metrics[key]
        if v >= t["crit"]:
            out[check] = ("crit", f"{key}={v}{unit} (>= {t['crit']})")
        elif v >= t["warn"]:
            out[check] = ("warn", f"{key}={v}{unit} (>= {t['warn']})")
        else:
            out[check] = None
    # 安全角 text/开关型(2026-11-04: 之前只采集不告警, hk-vm fail2ban 崩 22 分钟无人知)
    if "f2b" in metrics:
        out["f2b"] = ("warn", "fail2ban 不在运行(暴破封禁失效)") if metrics["f2b"] == "down" else None
    if "pwauth" in metrics:
        out["pwauth"] = ("crit", "sshd 密码认证仍开启(加固回退?)") if metrics["pwauth"] == 1 else None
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


def watchdogs() -> list[str]:
    """外部看门狗的 ssh 别名列表(本机私有配置 ~/.config/fleet-ops/watchdog, 逗号分隔可多个)。
    多看门狗互为备份: 推送失败只警告, 心跳副本各有各的超时判定。"""
    try:
        raw = (local_config_dir() / "watchdog").read_text().strip()
    except OSError:
        return []
    return [w.strip() for w in raw.replace("\n", ",").split(",") if w.strip()]


def classify_failure(stderr_line: str) -> str:
    """ssh 失败分两类:拒绝/认证失败说明对端有响应,只是不能采集(noaccess);其余按宕机(down)。"""
    low = stderr_line.lower()
    if "connection refused" in low or "permission denied" in low or "host key verification failed" in low:
        return "noaccess"
    return "down"


def pick_ssh_name(h: dict, resolves=ssh_name_resolves) -> str | None:
    """清单声明了 SSH 入口(ssh_alias 或 ssh_user)才去连。

    同一台机器在不同主机上叫法不同(mbp / mbp-ts / infer-01):依次试 ssh_alias、id、aliases。
    2026-12-03: 此前会退化到 access_name/id, 于是清单明确"无 SSH 入口"的机器仍被每轮探测 ——
    nas(22 端口从未开放, 见其 notes)与 mbp-5-rex(用户 2026-12-02 裁决"不自动授予 SSH/管理/
    派工权限"), 产出永久假告警(nas 连续 5928 次 / mbp-5-rex 连续 89 次)。
    判据与 ssh_config.fleet 生成器一致: 有 ssh_alias 或 ssh_user 才算有入口。
    """
    if not (h.get("ssh_alias") or h.get("ssh_user")):
        return None
    candidates = [h.get("ssh_alias"), h.get("access_name"), h["id"], *h.get("aliases", [])]
    for name in dict.fromkeys(c for c in candidates if c):
        if resolves(name):
            return name
    return None


def project_names(h: dict, record: dict) -> None:
    """名称只是状态的展示元数据；状态索引、历史与告警继续使用稳定 id。"""
    for key in ("id", "access_name", "display_name"):
        if key in h:
            record[key] = h[key]


def reach_severity(h: dict, state: str, thr: dict) -> str:
    """不可达的严重度:无法采集 < 预期离线(expected_offline)< 常离线(optional)< 笔记本(mobile)< 常驻机器。

    expected_offline 与 optional 的区别:前者是【临时】不可达(人工临时关机),
    后者是【长期】不在线。两者都不该按宕机叫醒人,故同取 optional 档(info)。
    """
    r = thr["reach"]
    if state == "noaccess":
        return r["noaccess"]
    if h.get("expected_offline"):
        return r.get("expected", r["optional"])
    if h["status"] == "optional":
        return r["optional"]
    if h["zone"] == "mobile":
        return r["mobile"]
    return r["active"]


# 2026-12-03: 半开连接(TCP 已建连、链路随后静默)此前要挂满外层 40s timeout 才被砍掉,
# 表现为"某机器突然超时"却查不出原因。ServerAlive 让 ssh 自己判死:
# 连续 3 次 5s 探活无应答即断开(≈15s), 远低于 40s 预算。
SSH_ALIVE_INTERVAL_S = 5
SSH_ALIVE_COUNT_MAX = 3
# 采集现场落盘开关: main() 里开启(生产路径)。导入即用(如离线测试)时不写盘。
_PROBE_TRACE = False


def _probe_trace(name: str, kind: str, exc: subprocess.TimeoutExpired) -> None:
    """把超时的现场落盘: 连接层错误 + 已被杀那一刻收到的输出尾部。

    TimeoutExpired 带着被中断时已收集到的 stdout/stderr, 这是区分"banner 交换挂死"
    与"远端脚本卡住"的唯一线索; 不落盘等于把现场扔了, 事后只能看到"超时"两个字。
    """
    stderr, stdout = exc.stderr, exc.stdout
    if isinstance(stderr, bytes):
        stderr = stderr.decode("utf-8", "replace")
    if isinstance(stdout, bytes):
        stdout = stdout.decode("utf-8", "replace")
    stderr = stderr or ""
    stdout = stdout or ""
    tail_err = stderr.strip().splitlines()[-1][:120] if stderr.strip() else "-"
    tail_out = stdout.strip().splitlines()[-1][:120] if stdout.strip() else "-"
    line = f"name={name} kind={kind} err={tail_err} out={tail_out}\n"
    if not _PROBE_TRACE:
        return
    path = state_dir() / "probe-timeout.log"
    try:
        if path.is_symlink():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as handle:
            handle.write(line)
    except OSError:
        return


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
            if not (h.get("ssh_alias") or h.get("ssh_user")):
                return {"state": "skipped", "reason": "清单未声明 SSH 入口(按契约不采集)"}
            return {"state": "skipped", "reason": "本机 ssh 配置无此主机(无路由,非宕机)"}
        cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", "-o", "StrictHostKeyChecking=yes",
               "-o", f"ServerAliveInterval={SSH_ALIVE_INTERVAL_S}",
               "-o", f"ServerAliveCountMax={SSH_ALIVE_COUNT_MAX}",
               name, "sh", "-s", "--", *args]
        label = name
    try:
        r = subprocess.run(cmd, input=PROBE + ("\n" + EXTRA_PROBES if EXTRA_PROBES else ""),
                           capture_output=True, text=True, timeout=40)
    except subprocess.TimeoutExpired as exc:
        # 超时 != 连不上: 可能是 banner 交换挂死 / KEX 停顿 / 远端脚本卡住。
        # 旧实现直接丢弃 stderr, 现场只剩"超时"二字, 永远分不清 ⇒ 先把部分输出落盘。
        # 注: 此处【不重试】—— 远端脚本挂死说明机器还活着只是慢, 再拨一次等于给
        #     已经在吃力的机器加倍负载(见 tests/test_collect_probe.py)。
        _probe_trace(label, "timeout", exc)
        return {"state": "down", "observation_result": "timeout", "reason": f"{label}: 超时"}
    if r.returncode != 0 and "os=" not in r.stdout:
        err = r.stderr.strip().splitlines()[-1][:80] if r.stderr.strip() else f"rc={r.returncode}"
        return {"state": classify_failure(err), "reason": f"{label}: {err}"}
    return {"state": "up", "probe_ms": round((time.time() - t0) * 1000), **parse_probe(r.stdout)}


def zone_outages(hosts: list[dict], results: list[dict]) -> dict[str, int]:
    """群体失联检测(2026-11-05): 同 zone 的 active 机器全灭是网段断电/出口故障级事件,
    单机 reach 告警(T2 被 tier 策略降级不推送)会集体漏报。返回 {zone: 灭机数};
    部分灭不报(单机事件), active <3 台的 zone 无统计意义。"""
    by_zone: dict[str, list] = {}
    for h, r in zip(hosts, results):
        if h["status"] == "active":
            by_zone.setdefault(h["zone"], []).append(r["state"])
    return {z: len(states) for z, states in by_zone.items()
            if len(states) >= 3 and all(s in ("down", "noaccess") for s in states)}


def main() -> int:
    global _PROBE_TRACE
    _PROBE_TRACE = True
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
        prev_state = json.loads((state_dir() / "state.json").read_text())
    except (OSError, ValueError):
        prev_state = {}
    prev_hosts, prev_ts = prev_state.get("hosts", {}), prev_state.get("ts") or 0

    # 采集 Tailnet peer 信息(用于拓扑连线)
    tailnet_peers = {}
    try:
        ts_output = subprocess.run(["tailscale", "status", "--json"],
                                   capture_output=True, text=True, timeout=5).stdout
        if ts_output:
            ts_data = json.loads(ts_output)
            tailnet_peers = ts_data.get("Peer", {})
    except Exception:
        pass  # tailscale 不可用，继续运行
    
    state = {"ts": time.time(), "collector": me, "hosts": {},
             "Peer": tailnet_peers,  # ← HawkUI-Fleet 需要这个来生成拓扑连线
             # 渲染投影: 插件(py3.9 无 tomllib)纯消费, 配置源单一(metrics.toml)
             "_metrics": {k: {"render": c.get("render", ""), "order": c.get("order", 99)}
                          for k, c in METRICS_CFG.items() if c.get("render")}}
    for h, res in zip(probed, results):
        project_names(h, res)
        res["tier"], res["zone"], res["role"] = h["tier"], h["zone"], h["role"]
        res["observed_at"] = state["ts"]
        transport = "local" if h["id"] == me else ("none" if res.get("state") == "skipped" else (h.get("reach") or "ssh"))
        res.setdefault("observation_source", {"collector": me, "transport": transport})
        res.setdefault("observation_result", {
            "up": "success", "skipped": "skipped", "noaccess": "noaccess", "down": "error",
        }.get(res.get("state"), "unknown"))
        # 连续失败计数:偶发超时不该立刻报警
        failing = res["state"] in ("down", "noaccess")
        res["fails"] = prev_hosts.get(h["id"], {}).get("fails", 0) + 1 if failing else 0
        if res["state"] == "up":
            # 网络速率差分: 计数器差 / 时间差;dt>=60 防 --only 调试产生天文速率,
            # uptime 回退 = 对端重启 = 计数器清零,跳过本轮
            p = prev_hosts.get(h["id"], {})
            dt = state["ts"] - prev_ts
            if (dt >= 60 and "net_rx_bytes" in res and "net_rx_bytes" in p
                    and res.get("uptime_s", 0) >= p.get("uptime_s", 0)):
                res["net_rx_kbps"] = round(max(0, res["net_rx_bytes"] - p["net_rx_bytes"]) * 8 / dt / 1000)
                res["net_tx_kbps"] = round(max(0, res["net_tx_bytes"] - p["net_tx_bytes"]) * 8 / dt / 1000)
            res["breaches"] = {k: v[0] if v else None for k, v in breaches(res, thr, h['role'], h['id']).items()}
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
            for check, br in breaches(res, thr, h['role'], h['id']).items():
                if br:
                    notify.send(h["id"], check, br[0], br[1])
                else:
                    notify.resolve(h["id"], check)

    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    # --only 调试时把未采集机器的上一轮数据并回,避免 state 缩成单机把 SwiftBar 面板闪灰。
    # 标记 partial + 实际采集名单: 观察投影(observation.project_host)据此把并回数据标
    # carried_forward(样本时间沿用旧轮), 否则并回数据被盖本轮 ts 假装新鲜(review 2026-11-07)。
    if a.only:
        state["collection_scope"] = "partial"
        state["selected_host_ids"] = sorted(h["id"] for h in probed)
        for hid, pdata in prev_hosts.items():
            if hid not in state["hosts"]:
                state["hosts"][hid] = {
                    **pdata, "observed_at": host_observed_at(hid, pdata, prev_state, state["ts"]),
                }
    tmp = d / "state.tmp"
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2))
    tmp.replace(d / "state.json")
    # 历史时序(SwiftBar sparkline 数据源): 每轮 append 精简一行,轮转由 rotate_logs 管
    # 记录哪些字段由 config/metrics.toml 的 history=true 决定(加趋势指标不再改代码)
    HIST_KEYS = tuple(k for k, c in sorted(METRICS_CFG.items()) if c.get("history"))
    row = {"ts": round(state["ts"]),
           **{hid: {k: r[k] for k in HIST_KEYS if k in r}
              for hid, r in state["hosts"].items() if r.get("state") == "up"}}
    with open(d / "history.jsonl", "a") as f:
        f.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    if a.notify:
        rec = heartbeat.beat("fleet-collect")
        for wd in watchdogs():
            if not heartbeat.push(rec, wd):
                print(f"警告: 心跳推送到外部看门狗 {wd} 失败", file=sys.stderr)

    up = sum(r["state"] == "up" for r in results)
    down = [h["id"] for h, r in zip(probed, results) if r["state"] == "down"]
    skipped = sum(r["state"] == "skipped" for r in results)
    # host 用 zone 名(不在清单 → tier_of 返回 None → 不降级, crit 直达 push 通道)
    if a.notify:
        outages = zone_outages(probed, results)
        for zone in sorted({h["zone"] for h in probed}):
            if zone in outages:
                notify.send(f"{zone}-zone", "outage", "crit",
                            f"{zone} 区 {outages[zone]} 台 active 机器全员失联(网段断电/出口故障?)")
            else:
                notify.resolve(f"{zone}-zone", "outage")
    print(f"采集完成: up={up} down={down or 0} skipped={skipped}  -> {d / 'state.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
