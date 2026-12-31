#!/opt/homebrew/bin/python3.13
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
import base64
import hashlib
import ipaddress
import json
import math
import os
import re
import shlex
import socket
import stat
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import heartbeat
import notify
from alert_lock import key_lock
from alert_store import sync_directory
from discovery_summary import summarize_discovery
from fleetlib import (CONFIG, MOBILE_ENDPOINT_NAME, REPO, active, load_endpoints, load_inventory,
                      load_toml, local_config_dir, local_host_id, state_dir,
                      swap_residue_assessment)

sys.path.insert(0, str(REPO))
from hawkui.observation import compare as threshold_crossed, host_observed_at
from hawkui.thresholds import OP as THRESHOLD_OP

# ---- 2026-11-04 配置化: 指标注册表 + 采集片段目录 ----
METRICS_CFG = load_toml(CONFIG / "metrics.toml").get("metrics", {})

I9_COLLECTOR = "unit-mac-03"
I9_ID = "compute-i9-01"
I9_TAILNET = "100.99.19.109"
I9_OBSERVER = "fleet-i9-observer"
I9_KEY_NAME = "id_ed25519_fleet_i9_observer"
I9_HOST_FINGERPRINT = "FeIe7QpZuhX2TfuPAYD33/6AtaHhKHNcWwxYM568gNE"
I9_REQUIRED = {"os", "load1", "cores", "mem_total_kb", "mem_avail_kb", "uptime_s", "disk_pct"}
I9_NET_COUNTERS = ("net_rx_bytes", "net_tx_bytes")
I9_NET_FIELDS = {*I9_NET_COUNTERS, "net_counter_format"}
I9_OPTIONAL = {"v6_addr", "cpu_pct", "swap_pct", "temp_c", "pwauth", "respire_ready", *I9_NET_FIELDS}
I9_OBSERVATION_SOURCE = {"collector": I9_COLLECTOR, "transport": "tailnet", "probe": "fleet-probe-v1"}
RESPIRE_BAD_MESSAGES = {
    "unready": "i9 Respire 服务未就绪。",
    "unavailable": "i9 Respire 本机就绪端点无法连接或响应超时。",
    "invalid": "i9 Respire 本机就绪响应格式无效。",
}
RESPIRE_MAX_SAMPLE_AGE = 120
RESPIRE_MIN_INTERVAL = 60
RESPIRE_MAX_INTERVAL = 660
RESPIRE_MARKER_LIMIT = 512
RESPIRE_CHECK = "respire-ready"
# 只登记已验收的节点。每项为连接 IP、SSH 端口、ED25519 SHA-256 指纹。
VPS_OBSERVER_TARGETS = {
    'aly': ('47.253.89.56', 22, 'tmdD8CDnUX3XO/nZvDmOBrc68ixdrifZB7mMx6mXnLs'),
    'tencent-light-01': ('82.156.154.76', 22, 'RPrrJ7baZG+nA8tuUwqjjQlrYw+agg/UWoZ96KSiwAY'),
    'bd-bj': ('120.48.23.127', 22, 'REWAR6gT086gfLzU7z5KQFzKLYOU4zaY2xzG9OAH8/s'),
    'bj-aly': ('39.105.203.11', 22, 'APi5GAMh809xpW70RscACGPBOcNVJ/QHpz1495wxW64'),
    'bwg3': ('176.122.177.208', 22, 'KopJ/liL/5MEYO0a8NulJ19y1xr7Of0mpz+A1ufti5A'),
    # bwg4(2026-12-25 纳管): 固定观察者直连公网 IP + 钉死 MBP known_hosts ED25519 指纹,
    # observer 账号 fleet-vps-observer 强制命令仅允许 fleet-vps-probe-v1(只读)。
    'bwg4': ('67.216.223.199', 22, 'wjPInXnvabdPYtV6LojX9ijiYqd7DYvs/4Vc+8GR9ls'),
    # bwg2(2026-12-10 加, 台账 §0.43): 它此前**不在**这张表里 ⇒ ⇒ 采集器按通用 alias
    # 通道走 192.168.77.1 系的 IPv6/代理路径 ⇒ ⇒ 自 12-01 起连续失败 1335 次。
    # 补进表 ⇒ ⇒ 改走**直连公网 IP + 钉死指纹**的固定观察者路径(地址取自清单的 lan_ip,
    # 指纹取自 MBP 已验证 known_hosts 的 ED25519 键 ⇒ ⇒ 不是 TOFU)。
    # ⚠ 截至 2026-12-10 实测: 该机从 MBP 与中枢**两条路径都不可达**(直连 IPv4 与 IPv6
    #   均超时)⇒ ⇒ 补表解决的是「走哪条路」, 不是「机器通不通」⇒ ⇒ 远端
    #   fleet-vps-observer 账号的公钥仍待机器恢复后再装。
    'bwg2': ('74.211.101.240', 22, 'R7Or4xryMs3Kl86jqGSDiQBidUQERZZ9LdLvw6X3UrE'),
    'hk-vm': ('143.203.52.36', 22, 'b6h2aSvgBumB2bt9W52GgarHM5k8DNmdikXWzOD/ve8'),
    'tencent-sv': ('43.173.115.36', 22, 'mowzRiVq4lvtt+1j/a90mc6Kp906guSJDf+efLKssMI'),
    "tencent-sh": ("43.142.115.242", 22, "kzKBUzyP2vg9fJnomeOdmZPrLb1t39TuQgrhgjEH9TE"),
}
VPS_OBSERVER_USER = "fleet-vps-observer"
VPS_OBSERVER_COMMAND = "fleet-vps-probe-v1"
# ⚠⚠⚥ 2026-12-10 22:4x 中枢实测(→ hk-vm, 经 tailnet 回落): 云 VPS 的 tailscaled 是
#   **DERP 中继**的 —— 它们的 UDP/41641 被云厂商封了(`tailscale ping` 实测
#   "pong … via DERP(hkg) in 273ms" + "direct connection not established")
#   ⇒⇒ SSH 的**握手(banner exchange)**要 10~13s, 探针本身(含 DERP 可达性检查)
#   最慢一次跑到 **45s**。
#   ⇒⇒ 而回落通道原来的预算只有 ConnectTimeout=5 / deadline=12 ⇒⇒ **每一次回落都超时**
#   ⇒⇒ 4 台**活着的** VPS(hk-vm / aly / bj-aly / tencent-sh)被报成 down。
#   ⇒⇒ 预算必须按**实测**给, 不能按「机房就在旁边」的直觉给。
#   ⚠ 代价: 最坏情况下单台 VPS 的观察耗时 = 公网 ~5s + 2 × 60s ⇒ 采集周期变长;
#     但这几台本来就在 5 分钟一轮的 cron 里并行跑 ⇒ 不影响其他主机。
VPS_TAILNET_CONNECT_TIMEOUT = 20
VPS_TAILNET_DEADLINE = 60
# 公网固定观察探针预算(2026-12-30 实测上调自 22)：远端内层脚本自身上限为 timeout 16s + kill 1s(最坏 17s)，
# 跨境公网到美西 VPS(aly/hk-vm/bwg4) RTT 与重传波动大(实测成功窗口 5~17.4s，差窗口可超 22s)，
# 原 22s 紧贴上界导致活着的 VPS 被周期性误判「VPS 固定探针超时」而 down；35s 覆盖远端上限加跨境波动余量。
VPS_PUBLIC_DEADLINE = 35
# 云 VPS 的 tailnet 对应节点(2026-12-10 中枢实测解出)。
# ⚠ 身份**不是靠人写的对应关系**认的, 而是靠**同一把钉死指纹**: tailnet 节点呈现的
#   ED25519 主机键指纹 == VPS_OBSERVER_TARGETS 里钉死的那个 ⇒ ⇒ 同一台机器(实测:
#   tencent-sh = 100.84.129.26 / cloud-vps-03 指纹 kzKBUzy… 全等 ⇒ 观察通道在 tailnet 上直接跑通)。
#   ⇒ ⇒ 指纹不匹配时 ssh 自己会拒(REMOTE HOST IDENTIFICATION HAS CHANGED)⇒ ⇒ fail-closed。
# ⚠ 两条路都够不着的两个, 故意**不在表里**:
#   bwg2 —— 被墙 VPS, 没有 tailnet 节点(且 observer 公钥尚未装)⇒ ⇒ 只能等它恢复。
#   compute-i9-01 —— 在单位站点, 它的 tailscaled 同样掉出控制面(与 unit-mac-04 同因)⇒ ⇒ tailnet 也不通。
VPS_OBSERVER_TAILNET_TARGETS = {
    "tencent-sv": "100.74.71.119",   # cloud-vps-01
    "hk-vm": "100.102.71.17",        # cloud-vps-02
    "tencent-sh": "100.84.129.26",   # cloud-vps-03
    "bj-aly": "100.105.22.93",       # cloud-vps-04
    # aly(cloud-vps-05) 2026-12-22 重装后 tailscaled 未运行，移除失效 tailnet 回落地址，公网观察者不可达时直接报公网原因。
    "bd-bj": "100.72.90.8",          # cloud-vps-06
    "bwg3": "100.104.110.44",        # cloud-vps-08
}
VPS_DERP_FIELDS = {"derp_bj_fail", "derp_sh_fail", "derp_light_fail"}
VPS_SECURITY_FIELDS = {"f2b", "sshbrute_today", "sshbrute_10m"}
VPS_OBSERVATION_SOURCE = {
    "collector": I9_COLLECTOR, "transport": "ssh", "probe": VPS_OBSERVER_COMMAND,
}

WORKER_WAVE_TARGETS = {
    'bot-02': ('192.168.77.22', '100.82.35.75', 'IBH3UyTTqDBzGCRT6MAy5oNc3w8oAO6891LsDAF42uo'),
    'bot-03': ('192.168.77.23', '100.105.254.65', 'MrTbH1brmki8CzUJMXDT5E3MZg2uDWXPFCSfB69yL+w'),
    'bot-04': ('192.168.77.24', '100.107.14.44', 'lXiXWZwQHzF60AroUuPP7OpLuvrEBNK1XZ7nEzy7z9o'),
    'bot-06': ('192.168.77.26', '100.75.196.93', '+kV+mc2FbnmBnLzi5LIQkxvxgRFwje/Moisog0q88kA'),
}

BACKUP_OBSERVER_TARGETS = {
    "bot-05": ("192.168.77.25", "100.71.54.25", "tnJnTNE3H35DXylv/p7ZVlsakdtWa5RFeV2Uo4QxqTY"),
    "bot-07": ("192.168.77.27", "100.68.58.50", "LMyUqvZzov0rpcd9Ikp5MNxommAcITo62Bc6p6kW1Tw"),
    "bot-08": ("192.168.77.28", "100.84.1.123", "4lnZzF/WBrezPUZzwEP/hBi+sAFr/VOqA1FKxz4Eark"),
}
BACKUP_OBSERVER_COMMAND = "fleet-backup-probe-v1"
BACKUP_OBSERVER_USER = "fleet-backup-observer"

BOT01_ID = "bot-01"
BOT01_LAN = "192.168.77.21"
BOT01_SOURCE = "192.168.77.203"
BOT01_ALIAS = "bot-01-observer"
BOT01_OBSERVER = "fleet-worker-observer"
BOT01_PROBE = "fleet-worker-probe-v1"
BOT01_KEY = "id_ed25519_fleet_worker_bot_01"
BOT01_PIN = "SqgpUA2P07VMym9kKPh8+rPJSOinnGc2idsP4iboEeA"
BOT01_PROFILE = "worker-bot-01-observer-profile.json"

STUDIO_ID = "unit-mac-04"
# ⚠ 2026-12-06 订正：旧值 100.73.85.45 是 04 迁移前的 tailnet IP（已失效），改为当前 IP。
STUDIO_TAILNET = "100.106.3.109"
STUDIO_LAN = "192.168.77.204"
STUDIO_USER = "xiamingxing"
STUDIO_KEY = "id_ed25519_fleet_studio_observer"
STUDIO_HOST_FINGERPRINT = "xfb76C6uj74I8LigJcNVpkKTX1EQyCmmsxMW+frbvJU"
STUDIO_PROBE = "studio-omlx-health-v1"
STUDIO_CHECK = "studio-omlx-ready"
STUDIO_BAD_MESSAGES = {
    "unready": "128G Studio 的 oMLX 尚未就绪。",
    "unavailable": "128G Studio 的 oMLX 本机服务不可用。",
    "invalid": "128G Studio 的 oMLX 监听、认证或就绪响应不符合配置。",
}

STUDIO_MODEL_VOLUME_CHECK = "studio-model-volume"
STUDIO_MODEL_VOLUME_MESSAGES = {
    "absent": "128G Studio 的 /Volumes/Model 未挂载。",
    "wrong_volume": "128G Studio 的 /Volumes/Model 已挂载，但卷身份与登记不符。",
}

SCHEDULER_ID = "control-01"
SCHEDULER_TAILNET = "100.64.110.118"
SCHEDULER_USER = "xiamingxing"
SCHEDULER_KEY = "observer"
SCHEDULER_FINGERPRINT = "PQcErAM1VRuyl69lKPj23JENdHDm6goKzCf9kF68hls"
SCHEDULER_PROBE = "scheduler-readiness-v1"
SCHEDULER_SCHEMA = "work-agent.task-hub-readiness/v1"
SCHEDULER_SCHEMA_V2 = "work-agent.task-hub-readiness/v2"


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
skip_cpu_sample=0
for probe_arg in "$@"; do
  if [ "$probe_arg" = "skip_cpu_sample" ]; then skip_cpu_sample=1; fi
done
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
  if [ "$skip_cpu_sample" -eq 1 ]; then
    echo "cpu_pct="
  else
    # ⚠⚠⚥ 2026-12-11 改(台账 §0.92): CPU% 改用 iostat, top 只作**封顶**兜底。
    #   事故(2026-12-11 MBP 实测): `/usr/bin/top -l 2 -n 0 -s 1` 要 **40.79s**(连 top -l 1 也一样)
    #   ⇒⇒ 整段远端脚本只有 **40s 共享预算** ⇒⇒ 预算被 top 吃光 ⇒⇒ **后面的 swap/内存片段
    #   根本没跑到** ⇒⇒ 采集面把「读不到」折成「没有」⇒⇒ infer-01 的 swap 告警停在**陈旧读数**
    #   上(实测连续 41 轮 partial_streak, reason=「探针超时(已收 7 项指标, 未跑完)」)。
    #   ⇒⇒ 而且 top 一直**违反** probes.d/_template.sh 的硬规矩:「任何可能阻塞在 I/O 上的
    #   外部命令必须封顶」—— top 从来没封顶过。
    #   iostat 实测 1.01s ⇒⇒ 改用它当主源; 取**最后一行**(第一行是开机均值);
    #   cpu 三元组(us/sy/id)在末尾 6 列之前 ⇒⇒ 用「倒数第 3 列」定位, 免得磁盘列数随机器变而错位;
    #   ⚠ 只认数据行(首列是数字)⇒⇒ 表头行不会被当成读数(表头的第 3 倒数列是 "disk8")。
    _cpu=""
    if [ -x /usr/sbin/iostat ]; then
      _cpu=$(/usr/sbin/iostat -c 2 -w 1 2>/dev/null | awk '$1 ~ /^[0-9.]/ && NF >= 6 { n = NF; id = $(n-3) }
        END { if (id != "") { gsub("%", "", id); if (id+0 >= 0) printf "%.1f", 100-id } }')
    fi
    if [ -z "$_cpu" ]; then
      # top 兜底: **必须封顶**(照 probes.d/vol_usage.sh 的 bg+kill 范式)⇒⇒ 不能再吃光预算;
      # 封顶后仍读不到 ⇒⇒ 整行输出空值 ⇒ 解析侧按「没有该指标」处理(读不到 ≠ 没有)。
      _ct="${TMPDIR:-/tmp}/.fleet-cpu-$$"
      ( /usr/bin/top -l 2 -n 0 -s 1 >"$_ct" 2>/dev/null ) & _cp=$!
      ( sleep 5; kill -TERM "$_cp" 2>/dev/null ) >/dev/null 2>&1 & _ck=$!
      wait "$_cp" 2>/dev/null
      kill -TERM "$_ck" 2>/dev/null
      _cpu=$(awk '/^CPU usage/{l=$0} END{n=split(l,f,", "); idle=100; for(i=1;i<=n;i++) if(f[i] ~ /idle/){gsub(/[^0-9.]/,"",f[i]); idle=f[i]+0} printf "%.1f", 100-idle}' "$_ct" 2>/dev/null)
      rm -f "$_ct" 2>/dev/null
    fi
    echo "cpu_pct=$_cpu"
  fi
  echo "swap_pct=$(sysctl -n vm.swapusage | awk -F'[= ]+' '{for(i=1;i<=NF;i++){if($i=="used")u=$(i+1); if($i=="total")t=$(i+1)}} END{gsub(/M/,"",u);gsub(/M/,"",t); if(t+0>0) printf "%.1f", 100*u/t; else printf "0.0"}')"
  # 只统计 <Link#> 行,否则每接口多地址行重复计数
  # ⚠ 必须带 -n（纯数字地址）：netstat 不加 -n 会对每个接口 IP 做反向 DNS 解析，
  #   当 DNS 上游挂死/无响应时（2026-12-30 unit-studio / studio-ts 实测 netstat -ib >15s 卡死、
  #   netstat -inb 仅 0.15s），反向解析会吃满 40s 探针预算 ⇒ 探针停在 swap_pct 后、net_rx 输出前超时成 partial。
  /usr/sbin/netstat -inb | awk '$3 ~ /^<Link/ && $1!="lo0"{rx+=$7; tx+=$10} END{print "net_rx_bytes="rx; print "net_tx_bytes="tx}'
  echo "temp_c="
fi
for a in "$@"; do
  case "$a" in
    v6)
      if curl -6 -s --noproxy '*' --max-time 4 -o /dev/null https://ipv6.icanhazip.com; then echo v6_egress=1; else echo v6_egress=0; fi ;;
    egress)  # 实验网出口:TCP 连国内公共 DNS 的 53 端口(不依赖 DNS 解析,也不依赖 ICMP)
      # FLEET_EGRESS: 供后续片段判断"本机有没有直连出口"(probes.d/derp_tcp.sh 用它决定
      #   直连 DERP 拨测是否适用)。⚠ 必须与 echo 同批赋值 —— 站点走救援代理时 egress=0,
      #   而"直连 DERP 拨测"在那台机器上根本没有意义(不输出指标, 不是输出 1)。
      if [ "$os" = Darwin ]; then
        if /usr/bin/nc -z -G 4 223.5.5.5 53 >/dev/null 2>&1; then echo egress=1; FLEET_EGRESS=1; else echo egress=0; FLEET_EGRESS=0; fi
      elif timeout 4 bash -c 'echo > /dev/tcp/223.5.5.5/53' 2>/dev/null; then echo egress=1; FLEET_EGRESS=1; else echo egress=0; FLEET_EGRESS=0; fi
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


def _mode_group_or_other_writable(mode) -> bool:
    """八进制权限位判「组/他可写」(组位或他位落在 2/3/6/7)。

    ⚠ 口径与 probes.d/ssh_auth_guard.sh 的 awk **完全一致**: 探针输出的是 '777' 这样的
      **数字串**, 而 config/metrics.toml 把它按 int 收 ⇒ ⇒ int('777') == 777(十进制)
      ⇒ ⇒ 这里必须取十进制表示的**末两位字符**当八进制数字来判, 不能 format(mode, 'o')
      (那会把 777 变成 '1411' ⇒ 判错)。
    """
    if isinstance(mode, bool) or not isinstance(mode, int):
        return False
    digits = str(int(mode))
    if len(digits) < 2:
        return False
    return digits[-2] in "2367" or digits[-1] in "2367"


def _omlx_ceiling_verdict(metrics: dict, thr: dict) -> tuple[str, str] | None:
    """机侧 oMLX 内存上限的漂移判定(2026-12-10, 台账 §0.58 / W7-F21)。

    ⚠ 为什么要有这条(实测, 不是推断): 仓内 README / run-resident.sh / omlx-autostart
      都写着「机侧 memory_guard_custom_ceiling_gb=80」⇒⇒ 但 2026-12-10 实测线上是
      **0.0 + tier=balanced** ⇒⇒ 顺着备份链看: 09:14 设过 80, **09:16 被 app 重启
      重写回默认** ⇒⇒ 此后一直是关着的 ⇒⇒ **四天没人知道** ⇒⇒ 加载预算守卫是当时
      **唯一**的防线 ⇒⇒ 而它的口径(权重)还与机侧(总占用)对不上(实测比值 1.70)。
    ⇒ ⇒ 这一条就是那道「机器管辖」的哨兵: 期望值在 thresholds.toml 的
      `[omlx_machine_ceiling_gb].expect`, 探针读不到就不判(读不到 ≠ 没有)。
    """
    expect = (thr.get("omlx_machine_ceiling_gb") or {}).get("expect")
    if expect is None:
        return None
    actual = metrics.get("omlx_machine_ceiling_gb")
    try:
        actual_f = float(actual)
        expect_f = float(expect)
    except (TypeError, ValueError):
        return ("warn", f"机侧 oMLX 内存上限读出来不是数: {actual!r} ⇒ ⇒ 判不了它是不是漂移了")
    if abs(actual_f - expect_f) <= 0.01:
        return None
    if actual_f <= 0:
        return ("warn",
                f"机侧 oMLX 内存上限是 **0**(= 没设自定义上限, 现在靠 tier + soft/hard threshold) "
                f"⇒ ⇒ 期望 {expect_f:g} GB(总占用口径)⇒ ⇒ **兜底驱逐那层是关着的** ⇒ ⇒ "
                f"只剩加载预算守卫一道防线 ⇒ ⇒ 请把它设回 {expect_f:g} 并重启 oMLX "
                f"(⚠ app 重启会把它重写回默认, 改完必须读回确认)")
    return ("warn",
            f"机侧 oMLX 内存上限是 {actual_f:g} GB ⇒ ⇒ 期望 {expect_f:g} GB(总占用口径) ⇒ ⇒ "
            f"兜底驱逐那层与加载预算守卫**对不上** ⇒ ⇒ 请核对 ~/.omlx/settings.json 的 "
            f"memory_guard_custom_ceiling_gb")


def _sshkey_perm_verdict(metrics: dict) -> tuple[str, str] | None:
    """SSH 授权层不合规的判定与文案(台账 §0.34 的订正)。

    ⚠ 此前文案写死「~/.ssh 权限/属主不合规 —— sshd 会静默忽略 authorized_keys
      (带外与采集通道将断)」⇒ ⇒ 两处不准: ① 实测不合规的是**家目录**(0777),
      `~/.ssh` 与公钥文件都合规 ⇒ ⇒ 指错了对象; ② 「通道将断」被实测证伪
      (两条独立路径的公钥认证都通)⇒ ⇒ 不能这么断言。
    ⇒ ⇒ 现在: 逐处点名 + 按后果分级 ——
      · `~/.ssh` 或 `authorized_keys` 不合规 ⇒ ⇒ crit(那才是 sshd 一定会忽略的那一处);
      · 仅**家目录**不合规 ⇒ ⇒ warn(按 OpenSSH 上游 safe_path() 会忽略, 但实测该机
        仍接受公钥 ⇒ ⇒ 属配置与实现不一致, 不作断言)。
    ⇒ ⇒ 判据本身不动(与上游一致, 放松等于放松全舰队的 ssh 授权层安全检查)。
    """
    if metrics.get("sshkey_perm_bad") != 1:
        return None
    home = metrics.get("sshhome_mode")
    sdir = metrics.get("sshdir_mode")
    key = metrics.get("sshkey_mode")
    bad = []
    if home is not None and _mode_group_or_other_writable(home):
        bad.append(f"家目录 {home:03d}")
    if sdir is not None and _mode_group_or_other_writable(sdir):
        bad.append(f"~/.ssh {sdir:03d}")
    if key is not None and _mode_group_or_other_writable(key):
        bad.append(f"authorized_keys {key:03d}")
    where = "、".join(bad) if bad else "家目录 / ~/.ssh / authorized_keys 之一"
    crit = any(part.startswith("~/.ssh") or part.startswith("authorized_keys") for part in bad)
    if crit:
        return "crit", (f"SSH 授权层不合规: {where} 组/他可写 ⇒ ⇒ sshd 会静默忽略 "
                        f"authorized_keys ⇒ ⇒ 带外与采集通道会断(建议 chmod 700 / 600)")
    return "warn", (f"SSH 授权层不合规: {where} 组/他可写 ⇒ ⇒ 按 OpenSSH StrictModes "
                    f"该路径下的 authorized_keys 会被忽略(建议 chmod 700); "
                    f"⚠ 实测该机仍接受公钥 ⇒ ⇒ 属配置与实现不一致, 不作断言")


def _swap_verdict(value, metrics: dict, thr: dict, t: dict) -> tuple[str, str] | None:
    """swap 告警的判定与文案(台账 §0.35 的判据侧改造)。

    为什么不能再只看百分比: macOS 的 `vm.swapusage` used 测的是**已换出页的总量** ——
    没有新压力时那些页不会被换回来 ⇒ ⇒ 百分比会长期停在高位 ⇒ ⇒ 实测中枢 4 条 swap
    firing 里 3 条是「历史换出残留」而不是当前内存压力。

    ⇒ ⇒ 判据是**多条件合取**(本体在 fleetlib.swap_residue_assessment, 判定侧与检测侧共用):
      swap 高位 **且** 当前 RAM 宽裕 **且** swap 还有余量 **且** compressor 没到崩溃现场的比值。
    ⚠ 第三条是必需的, 不是冗余: 2026-12-05 unit-mac-04 内核 panic 前 swap 95.4% 而
      RAM 只用了 38%(swap 余量仅 47MB) ⇒ ⇒ 只看 RAM 会把这个**已知真阳性**错判成残留
      ⇒ ⇒ 余量不足 ⇒ ⇒ 一律当真风险。
    ⚠⚠⚥ 第四条是 2026-12-11 加的(台账 §0.92): panic 日志把崩溃现场写成了两个
      **可实测的百分比**(compressor segments 100% / compressed pages 21-25%)⇒ ⇒ 判据据此
      锚到崩溃现场。第三条的下限同日从 1024 收到 256(锚点 = 崩溃现场那次的 47MB 余量)
      ⇒ ⇒ 净效果是「判残留」需要的证据**比旧版更多**(多两条硬护栏), 不是更少。

    ⇒ ⇒ 处置是**降级不是抑制**: 成立 ⇒ ⇒ severity 降为 info(键还在、问题消失才 resolve;
      info 不进 SwiftBar 告警位、不推手机)⇒ ⇒ 不成立 ⇒ ⇒ 保持 warn/crit 原样。
    ⇒ ⇒ 判据组: config/thresholds.toml 的 [swap_residue](与 drift_check 的同名检查共用
      **同一组** ⇒ ⇒ 检测侧与判定侧永远同口径)。
    """
    sev = None
    if threshold_crossed(value, THRESHOLD_OP, t["crit"]):
        sev = "crit"
    elif threshold_crossed(value, THRESHOLD_OP, t["warn"]):
        sev = "warn"
    if sev is None:
        return None
    crossed = t["crit"] if sev == "crit" else t["warn"]
    # ⚠ 判据本体在 fleetlib.swap_residue_assessment —— 判定侧(这里)与检测侧(drift_check)
    #   必须**永远同口径** ⇒⇒ 同一条规则只能有一份实现(台账 §0.92)。
    assess = swap_residue_assessment(metrics, thr)
    detail = assess["detail"]
    ctx = []
    mem = detail.get("mem_used_pct")
    free = detail.get("swap_free_mb")
    if isinstance(mem, (int, float)):
        ctx.append(f"当前内存 {mem:g}%")
    if isinstance(free, (int, float)):
        ctx.append(f"swap 余量 {free:g} MB")
    if assess["verdict"] == "residue":
        sig = []
        seg = detail.get("compressor_seg_pct")
        comp = detail.get("compressor_pages_pct")
        if isinstance(seg, (int, float)):
            sig.append(f"compressor segments {seg:g}%")
        if isinstance(comp, (int, float)):
            sig.append(f"compressed pages {comp:g}%")
        extra = f" | {' | '.join(sig)}" if sig else ""
        return "info", (f"swap_used_pct={value}% ({THRESHOLD_OP} {crossed}) —— 历史换出残留, "
                        f"当前无内存压力({' | '.join(ctx)}{extra}) ⇒ ⇒ 紧迫度低(不抑制, 键仍在)")
    if assess["verdict"] == "panic_sig":
        # 接近 2026-12-05 的崩溃现场 ⇒⇒ 一律当真风险, 不当残留(文案必须点明为什么)。
        sig = []
        seg = detail.get("compressor_seg_pct")
        comp = detail.get("compressor_pages_pct")
        if isinstance(seg, (int, float)):
            sig.append(f"compressor segments {seg:g}%")
        if isinstance(comp, (int, float)):
            sig.append(f"compressed pages {comp:g}%")
        return sev, (f"swap_used_pct={value}% ({THRESHOLD_OP} {crossed}) | {' | '.join(ctx)}"
                     f" | {' | '.join(sig)} ⇒ ⇒ 接近 2026-12-05 内核 panic 的崩溃现场"
                     f"(segments 100% / compressed pages 21-25%) ⇒ ⇒ 一律当真风险, 不当残留")
    tail = f" | {' | '.join(ctx)}" if ctx else ""
    return sev, f"swap_used_pct={value}% ({THRESHOLD_OP} {crossed}){tail}"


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
                             ("sshbrute", "sshbrute_10m", "次"),
                             ("panic", "panic_count_24h", "次"),
                             ("omlx_load", "omlx_loaded_gb", "GB"),
                             ("omlx_loading", "omlx_loading_models", "个"),
                             ("tb_ip_acio", "tb_ip_acio_fw_2m", "次/2m")):
        if key not in metrics:
            continue
        # 阈值组缺失不该让整个采集器崩(thresholds.toml 是可编辑的, 有人删掉一组就炸全队)。
        t = thr.get(key)
        if not t:
            continue
        v = metrics[key]
        # 算子只有一个出处: hawkui/thresholds.py 的 OP(>=)—— 面板用同一份规则判定,
        # 采集器与面板必须对同一个数值给出同一个严重度(DoD G7)。
        # ⚠ 这里**不许**再写死 > 或 >=: 2026-12-05 最终评审 I-2 实证过, 改回 ">"
        #   全套测试仍然全绿 ⇒ 口径分歧可以静默复活。
        if threshold_crossed(v, THRESHOLD_OP, t["crit"]):
            out[check] = ("crit", f"{key}={v}{unit} ({THRESHOLD_OP} {t['crit']})")
        elif threshold_crossed(v, THRESHOLD_OP, t["warn"]):
            out[check] = ("warn", f"{key}={v}{unit} ({THRESHOLD_OP} {t['warn']})")
        else:
            out[check] = None
    # swap 单独判(2026-12-10, 台账 §0.35): 纯百分比会把「历史换出残留」当成当前内存压力
    # ⇒ ⇒ 判据是三条件合取, 成立则**降级**为 info(不抑制)。
    if "swap_used_pct" in metrics and thr.get("swap_used_pct"):
        out["swap"] = _swap_verdict(metrics["swap_used_pct"], metrics, thr, thr["swap_used_pct"])
    # 安全角 text/开关型(2026-11-04: 之前只采集不告警, hk-vm fail2ban 崩 22 分钟无人知)
    if "f2b" in metrics:
        out["f2b"] = ("warn", "fail2ban 不在运行(暴破封禁失效)") if metrics["f2b"] == "down" else None
    if "pwauth" in metrics:
        out["pwauth"] = ("crit", "sshd 密码认证仍开启(加固回退?)") if metrics["pwauth"] == 1 else None
    # SSH 授权层(2026-12-05): sshd 会**静默忽略**权限/属主不合规的 authorized_keys,
    # 现场只有一句 "Permission denied" ⇒ 把这个前提本身变成可判定的指标。
    # ⚠ 2026-12-10 订正(台账 §0.34): 文案与分级都改了 —— 指名**实际不合规的那一处**
    # (实测坏的是家目录, 不是 ~/.ssh), 且「通道将断」这个后果在实测里被证伪 ⇒ ⇒ 不再断言。
    if "sshkey_perm_bad" in metrics:
        out["sshkey_perm"] = _sshkey_perm_verdict(metrics)
    # 机侧 oMLX 内存上限的漂移(2026-12-10, 台账 §0.58 / W7-F21):
    # 仓内/README/脚本都写着 memory_guard_custom_ceiling_gb=80, 而 2026-12-06 09:14 设过、
    # 09:16 被 app 重启重写回 0.0 + tier=balanced ⇒⇒ 四天没人知道 ⇒⇒ 机侧那道「兜底驱逐」是**关着的**。
    # ⚠ 探针**读不到**这个键 ⇒ ⇒ 不报(读不到 ≠ 没有)⇒ ⇒ 这里只判「读到了但不对」。
    if "omlx_machine_ceiling_gb" in metrics:
        out["omlx_ceiling"] = _omlx_ceiling_verdict(metrics, thr)
    # Tailscale 运行形态隐患: 只对 thresholds.toml 里点名的机器告警(见 [ts_gui_only].alert_hosts)
    # 文案只陈述【我们观察到的事实】(只有应用进程、没有 tailscaled 守护进程)+ 处置建议,
    # 不断言装的是哪个商店包(探针分辨不了)—— 见评审 I-2。
    tg = thr.get("ts_gui_only", {})
    if "ts_gui_only" in metrics and host in (tg.get("alert_hosts") or ()):
        out["ts_gui"] = None if metrics["ts_gui_only"] == 0 else (
            "warn", "Tailscale 只有应用进程、没有 tailscaled 守护进程 —— 图形登录会话依赖风险"
                    "(重启后无人登录即失联); 建议改装 open-source tailscaled(brew + root LaunchDaemon, 计划 B4)")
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


# 家里小米路由的 NAT-PMP 对外地址是 192.168.1.2。第一次 TCP 打在不可达的洞上。
# 2026-12-03 11:03 实测：同轮紧接着再拨一次，两次都是 Operation timed out；
# 等 tailscale ping 收到 pong 之后，同一台机器 1 秒内连上。ping 的退出码
# 在「只有 DERP、没有直连」时仍可能是 1，所以这里不看退出码。
# 连接超时预热并重试一次。
# 实验室 192.168.77.0/24 上，阻塞 TCP 已经成功时，OpenSSH 自己的 connect
# 曾出现 EHOSTUNREACH。先用原生 ssh，仅在实验室直连失败后用 lab_connect.py 重试。
# 原有 ProxyCommand 和 ProxyJump 由 ssh 自己处理。无路由仍只重试一次。
# 拒绝和探针挂死不重试。
SSH_CONNECT_TIMEOUT_S = 8
SSH_CONNECT_ATTEMPTS = 2
LAB_LAN = ipaddress.ip_network("192.168.77.0/24")
LAN_NEIGHBOR_TRIES = 2
LAN_NEIGHBOR_PAUSE_S = 0.8
NOROUTE_RETRY_PAUSE_S = 1.0
_LAN_UNREACHABLE = {51, 65}  # ENETUNREACH, EHOSTUNREACH
_LAN_TRACE = False
LAB_CONNECT_PY = r'''import os
import select
import socket
import sys


def _write_all(fd, data):
    view = memoryview(data)
    while view:
        wrote = os.write(fd, view)
        if wrote <= 0:
            return False
        view = view[wrote:]
    return True


def _send_all(sock, data):
    view = memoryview(data)
    while view:
        sent = sock.send(view)
        if sent <= 0:
            return False
        view = view[sent:]
    return True


def _splice(sock):
    # buffer.read(n) waits until n bytes or EOF, so the SSH handshake never leaves stdin.
    infd = sys.stdin.fileno()
    outfd = sys.stdout.fileno()
    sockfd = sock.fileno()
    watch = [sockfd, infd]
    while watch:
        try:
            readable, _, _ = select.select(watch, [], [])
        except (OSError, ValueError):
            return
        for fd in readable:
            if fd == sockfd:
                try:
                    data = sock.recv(65536)
                except OSError:
                    return
                if not data or not _write_all(outfd, data):
                    return
            elif fd == infd:
                try:
                    data = os.read(infd, 65536)
                except OSError:
                    data = b""
                if not data:
                    try:
                        sock.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    watch = [sockfd]
                elif not _send_all(sock, data):
                    return


def main():
    if len(sys.argv) != 3:
        sys.stderr.write("lab-connect errno=0\n")
        return 1
    host = sys.argv[1]
    try:
        port = int(sys.argv[2])
    except ValueError:
        sys.stderr.write("lab-connect errno=0\n")
        return 1
    if port < 1 or port > 65535 or (not host) or (" " in host) or ("\n" in host):
        sys.stderr.write("lab-connect errno=0\n")
        return 1
    try:
        sock = socket.create_connection((host, port), 8)
    except OSError as exc:
        sys.stderr.write("lab-connect errno=%s\n" % (exc.errno or 0))
        return 1
    try:
        _splice(sock)
    finally:
        try:
            sock.close()
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''


def ssh_endpoint(name: str) -> tuple[str, int, str] | None:
    """读取可直接拨号或预热跳板的配置，显式 ProxyCommand 由 SSH 自己处理。"""
    try:
        result = subprocess.run(["ssh", "-G", name], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    host, port, jump = "", 22, ""
    for line in result.stdout.splitlines():
        key, _, value = line.partition(" ")
        value = value.strip()
        if key == "proxycommand" and value and value.lower() != "none":
            return None
        if key == "hostname":
            host = value
        elif key == "port":
            try:
                port = int(value)
            except ValueError:
                port = 22
        elif key == "proxyjump" and value.lower() != "none":
            jump = value
    if not host:
        return None
    return host, port, jump


def warm_lan_neighbor(host: str, port: int, timeout: float = 1.0) -> str:
    """阻塞 connect，让内核等完 ARP。ssh 自己的 connect 不等。"""
    sock = socket.socket()
    sock.settimeout(timeout)
    try:
        sock.connect((host, port))
        return "open"
    except ConnectionRefusedError:
        return "refused"
    except socket.timeout:
        return "timeout"
    except OSError as exc:
        if exc.errno in _LAN_UNREACHABLE:
            return "noroute"
        return "other"
    finally:
        sock.close()


def _warm_until_answered(host: str, port: int) -> str:
    result = "other"
    for attempt in range(LAN_NEIGHBOR_TRIES):
        result = warm_lan_neighbor(host, port)
        if result in ("open", "refused"):
            return result
        if attempt + 1 < LAN_NEIGHBOR_TRIES:
            time.sleep(LAN_NEIGHBOR_PAUSE_S)
    return result


def prepare_lan_connect(name: str) -> str | None:
    """直连实验室网段前预热邻居。有跳板时预热跳板，不预热跳板后面的地址。"""
    seen: set[str] = set()
    current = name
    while current and current not in seen and len(seen) < 3:
        seen.add(current)
        endpoint = ssh_endpoint(current)
        if endpoint is None:
            return None
        host, port, jump = endpoint
        if jump:
            current = jump
            continue
        try:
            if ipaddress.ip_address(host) in LAB_LAN:
                return _warm_until_answered(host, port)
        except ValueError:
            return None
        return None
    return None


def direct_lab_dial(name: str) -> tuple[str, int] | None:
    """第一跳就是实验室网段时返回地址。有跳板则返回 None，避免 ProxyCommand 盖掉 ProxyJump。"""
    endpoint = ssh_endpoint(name)
    if endpoint is None:
        return None
    host, port, jump = endpoint
    if jump:
        return None
    try:
        if ipaddress.ip_address(host) in LAB_LAN:
            return host, port
    except ValueError:
        return None
    return None


def ensure_lab_connect() -> Path | None:
    """把阻塞式转发写到状态目录。拒绝符号链接；内容没变就不再写。"""
    path = state_dir() / "lab_connect.py"
    try:
        if path.is_symlink() or path.parent.is_symlink():
            return None
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file() and path.read_text() == LAB_CONNECT_PY and (path.stat().st_mode & 0o777) == 0o700:
            return path
        tmp = path.with_name(".lab_connect.py.tmp")
        if tmp.is_symlink():
            return None
        tmp.write_text(LAB_CONNECT_PY)
        os.chmod(tmp, 0o700)
        os.replace(tmp, path)
        return path
    except OSError:
        return None


def _lan_trace(name: str, warm: str | None, err: str) -> None:
    if not _LAN_TRACE or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", name):
        return
    errno = ""
    match = re.search(r"errno=(\d+)", err)
    if match:
        errno = " errno=" + match.group(1)
    if ssh_connect_no_route(err):
        klass = "noroute"
    elif ssh_connect_timed_out(err):
        klass = "timeout"
    else:
        klass = classify_failure(err)
    line = f"name={name} warm={warm or '-'} class={klass}{errno}\n"
    path = state_dir() / "lan-prime.log"
    try:
        if path.is_symlink():
            return
        with path.open("a") as handle:
            handle.write(line)
    except OSError:
        return


def ssh_connect_timed_out(stderr: str) -> bool:
    """macOS ssh 写 Operation timed out，OpenSSH 写 Connection timed out。

    ServerAlive 判死时 ssh 写 "Timeout, server not responding." —— 同样是链路死了,
    与连接层超时同口径, 应当一样重试一次(否则半开连接会直接定性成 down 而失去重试机会)。
    """
    low = stderr.lower()
    return "timed out" in low or "server not responding" in low


def ssh_connect_no_route(stderr: str) -> bool:
    if stderr.lower() in {"no route to host", "network is unreachable"}:
        return True
    match = re.fullmatch(r"lab-connect errno=([0-9]{1,3})", stderr)
    return match is not None and int(match[1]) in _LAN_UNREACHABLE


_SSH_CONNECT_ERROR = re.compile(
    r"(?:ssh: connect to host (?P<host>[A-Za-z0-9_.:%-]{1,255}) port [0-9]{1,5}: "
    r"|channel [0-9]{1,6}: open failed: connect failed: )"
    r"(?P<reason>No route to host|Network is unreachable|Operation timed out|"
    r"Connection timed out|Connection refused)\.?", re.IGNORECASE,
)
_SSH_HANDSHAKE_TIMEOUT = re.compile(
    r"(?:Connection timed out during banner exchange|"
    r"Connection to (?P<host>[A-Za-z0-9_.:%-]{1,255}) port [0-9]{1,5} timed out)\.?",
    re.IGNORECASE,
)


def ssh_failure(stderr: str, rc: int) -> tuple[str, str]:
    """提取最后一条可识别的错误。握手收尾不覆盖前面的连接错误，认证拒绝优先。"""
    reason, endpoint = f"rc={rc}", ""
    for raw in stderr.splitlines():
        line = raw.strip()
        if re.fullmatch(r"(?:[^\s:]+: )?Permission denied(?: \([a-z,-]+\))?\.?", line, re.IGNORECASE):
            return "Permission denied", ""
        if line.lower() == "host key verification failed.":
            return "Host key verification failed", ""
        match = _SSH_CONNECT_ERROR.fullmatch(line)
        if match:
            current = match["reason"]
            if classify_failure(current) == "noaccess":
                return current, ""
            reason, endpoint = current, match["host"] or ""
        elif match := _SSH_HANDSHAKE_TIMEOUT.fullmatch(line):
            endpoint = match["host"] or ""
            reason = "Connection timed out" if endpoint else "Connection timed out during banner exchange"
        elif re.fullmatch(r"lab-connect errno=[0-9]{1,3}", line):
            reason, endpoint = line, ""
    return reason, endpoint


def tailnet_alive(endpoint: str, timeout_s: int = 6) -> bool:
    """tailnet 判活: `tailscale ping` 通即认为对端可达(与 SSH 无关)。

    ⚠ 只用于「SSH 不通」之后的二级判据。tailscale ping 走 tailnet 控制面/数据面,
      SSH 走 TCP:22 —— 两者可以一个通一个不通(control-01 的防火墙 stealth 就是).
      ping 通 ⇒ 机器活着, 只是采集通道被挡 ⇒ 判 noaccess 而非 down。
    ⚠ 必须用 resolve_tailscale_bin 选真 CLI: Mac 上 `~/.local/bin/tailscale` 可能是
      自动注入 socket 的 wrapper, 再传 `--socket` 会 rc=2(§0.91 同类坑)。
    """
    match = re.search(r"\b100\.\d{1,3}\.\d{1,3}\.\d{1,3}\b", endpoint)
    if not match:
        return False
    try:
        from tailscale_runtime import tailscale_command  # type: ignore[import-not-found]
    except ModuleNotFoundError:
        from tools.tailscale_runtime import tailscale_command  # type: ignore[import-not-found]
    try:
        cmd = tailscale_command("ping", f"--timeout={timeout_s}s", match.group(0))
    except FileNotFoundError:
        return False
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s + 4)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0 and "pong from" in (r.stdout or "")


def warm_tailscale_path(stderr: str) -> None:
    """用 tailscale ping 把 100.x 的路径从无效打洞切到 DERP，再交给第二次 ssh。

    ⚠ 2026-12-22 修(§0.91): 原来用**裸命令名** `"tailscale"`, 依赖 cron/systemd 的
      PATH —— 采集器在 `*/5 * * * *` 的 cron 里跑, PATH 通常只有 /usr/bin:/bin,
      而 tailscale 在 /opt/homebrew/bin ⇒ `FileNotFoundError` 被 except 静默吞掉,
      **预热从未生效**。改为经 tailscale_runtime.resolve_tailscale_bin() 取绝对路径。
    ⚠ `--c 1` 是**有效**标志(tailscale 1.106.7 实测 rc=0, 单次即停), 保留。
    """
    match = re.search(r"\b100\.\d{1,3}\.\d{1,3}\.\d{1,3}\b", stderr)
    if not match:
        return
    try:
        from tailscale_runtime import resolve_tailscale_bin  # type: ignore[import-not-found]
    except ModuleNotFoundError:
        from tools.tailscale_runtime import resolve_tailscale_bin  # type: ignore[import-not-found]
    try:
        binp = resolve_tailscale_bin()
    except FileNotFoundError:
        return
    if not binp:
        return
    try:
        subprocess.run(
            [binp, "ping", "--timeout", "5s", "--c", "1", match.group(0)],
            capture_output=True, text=True, timeout=8,
        )
    except (OSError, subprocess.SubprocessError):
        return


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


NAS_STORAGE_PROBE = '# Only invoked for the registered unit NAS by the official collector.\n(\n    set -eu\n    export LC_ALL=C\n    test "$(hostname -s)" = DH4300PLUS-F517\n    volume=$(findmnt -nr -M /volume1 -t btrfs -o SOURCE)\n    test -b "$volume"\n    lsblk -snr -o KNAME,TYPE "$volume" | grep -Fxq \'md1 raid5\'\n    raid=/sys/block/md1/md\n    test "$(cat "$raid/level")" = raid5\n    active=$(cat "$raid/array_state")\n    action=$(cat "$raid/sync_action")\n    disks=$(cat "$raid/raid_disks")\n    degraded=$(cat "$raid/degraded")\n    capacity=$(df -B1 --output=size,used,avail /volume1 | tail -1)\n    archive=/volume1/backups/models-archive\n    test -d "$archive" && test ! -L "$archive"\n    test "$(findmnt -nr -T "$archive" -o TARGET)" = /volume1\n    access=$(stat -c \'%a %u %g\' "$archive")\n    writable=0\n    test ! -w "$archive" || writable=1\n    printf \'nas_storage_v1=%s %s %s %s %s %s\\n\' "$capacity" "$disks" "$degraded" "$active" "$action" "$access $writable"\n) 2>/dev/null || :'


def parse_nas_storage(text: str) -> dict:
    rows = [line.partition("=")[2] for line in text.splitlines() if line.startswith("nas_storage_v1=")]
    if not rows:
        return {"state": "unverified"}
    if len(rows) != 1 or len(rows[0]) > 190:
        return {"state": "invalid"}
    fields = rows[0].split()
    if len(fields) != 11:
        return {"state": "invalid"}
    total, used, free, disks, degraded, active, action, mode, uid, gid, writable = fields
    if (not all(re.fullmatch(r"[0-9]{1,15}", value) for value in (total, used, free, disks, degraded, uid, gid))
            or re.fullmatch(r"[0-7]{3,4}", mode) is None
            or active not in {"clear", "inactive", "readonly", "read-auto", "clean", "active", "write-pending", "active-idle"}
            or action not in {"idle", "frozen", "resync", "recover", "reshape", "check", "repair"}
            or writable not in {"0", "1"}):
        return {"state": "invalid"}
    total, used, free, disks, degraded, uid, gid = map(int, (total, used, free, disks, degraded, uid, gid))
    if not (max(used, free) <= total and 0 < total and 1 <= disks <= 64 and 0 <= degraded <= disks):
        return {"state": "invalid"}
    if active in {"clear", "inactive", "readonly", "read-auto"}:
        state = "inactive"
    elif degraded:
        state = "degraded"
    elif action != "idle":
        state = "syncing"
    else:
        state = "healthy"
    return {"state": state, "total_bytes": total, "used_bytes": used, "available_bytes": free,
            "raid_level": "raid5", "raid_disks": disks, "degraded_disks": degraded, "raid_action": action,
            "archive_mode": mode, "archive_owner_uid": uid, "archive_group_gid": gid,
            "archive_access": "writable" if writable == "1" else "read_only"}


def _partial_probe_result(label: str, stdout: str | bytes | None, t0: float) -> dict | None:
    """探针超时但**已经吐出指标** ⇒ 那台机器是活的, 只是没跑完 ⇒ 不能判 down。

    事故依据(2026-12-10 中枢实测): 站点没 WAN 时 macOS 的 `nc -z -w` 不约束 connect
    (单端点实测 **75.09s**)⇒ 远端脚本卡死 ⇒ 40s 共享预算耗尽 ⇒ 采集器只看到"超时"
    ⇒ 把 unit-mac-03 / studio-ts / unit-studio / unit-mac-04 四台**活着的**机器判成 down。

    什么时候仍判 down: 连 `os=` 都没吐出来 ⇒ 没有证据证明对端活着(可能 banner 交换就挂了)
    ⇒ ⇒ 按契约 fail-closed, 不折成"疑似在线"。

    为什么也不折成"全绿"(AGENTS.md 硬纪律「读不到 ≠ 没有」): 未取到的指标**不输出**
    (parse_probe 对缺项留空, 不会拿 0 当实测值)⇒ ⇒ 同时必须把**覆盖率**一起报出来,
    让读数的人知道这一轮只拿到了一部分, 而不是"全都有"。
    """
    if isinstance(stdout, bytes):
        stdout = stdout.decode("utf-8", "replace")
    stdout = stdout or ""
    if "os=" not in stdout:
        return None
    fields = sum(1 for line in stdout.splitlines() if "=" in line)
    return {
        "state": "up",
        "probe_ms": round((time.time() - t0) * 1000),
        **parse_probe(stdout),
        "probe_partial": True,
        "probe_coverage": {"fields": fields, "complete": False},
        "observation_result": "partial",
        "reason": f"{label}: 探针超时(已收 {fields} 项指标, 未跑完)",
    }


def probe_host(h: dict, me: str | None, want_v6: bool) -> dict:
    t0 = time.time()
    args = ["v6"] if want_v6 else []
    if h.get("zone") == "mobile" and h.get("os") == "macos":
        # A two-sample top invocation hung for >40s on the mobile MBP, turning a
        # successful SSH connection into a false host-down. Keep liveness probing
        # independent from this optional metric on mobile macOS nodes.
        args.append("skip_cpu_sample")
    if h["zone"] == "lab":
        args.append("egress")
    if h["os"] == "windows" or h["status"] == "unregistered":
        return {"state": "skipped", "reason": f"{h['os']}/{h['status']}"}
    script = PROBE + ("\n" + EXTRA_PROBES if EXTRA_PROBES else "")
    nas_probe = (h["id"] == "unit-nas-01" and me == I9_COLLECTOR
                 and socket.gethostname().split(".", 1)[0] == I9_COLLECTOR)
    if nas_probe:
        script += "\n" + NAS_STORAGE_PROBE + "\n"
    name = None
    warm = None
    dial = None
    endpoint = ""
    if h["id"] == me:
        cmd, label, attempts = ["sh", "-s", "--", *args], "local", 1
    else:
        name = pick_ssh_name(h)
        if name is None:
            if not (h.get("ssh_alias") or h.get("ssh_user")):
                return {"state": "skipped", "reason": "清单未声明 SSH 入口(按契约不采集)"}
            return {"state": "skipped", "reason": "本机 ssh 配置无此主机(无路由,非宕机)"}
        cmd = ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={SSH_CONNECT_TIMEOUT_S}",
               "-o", "StrictHostKeyChecking=yes",
               "-o", f"ServerAliveInterval={SSH_ALIVE_INTERVAL_S}",
               "-o", f"ServerAliveCountMax={SSH_ALIVE_COUNT_MAX}"]
        cmd.extend([name, "sh", "-s", "--", *args])
        label, attempts = name, SSH_CONNECT_ATTEMPTS
    r = None
    for attempt in range(attempts):
        try:
            r = subprocess.run(cmd, input=script, capture_output=True, text=True, timeout=40)
        except subprocess.TimeoutExpired as exc:
            # 超时 != 连不上: 可能是 banner 交换挂死 / KEX 停顿 / 远端脚本卡住。
            # 旧实现直接丢弃 stderr, 现场只剩"超时"二字, 永远分不清 ⇒ 先把部分输出落盘。
            # 注: 此处【不重试】—— 远端脚本挂死说明机器还活着只是慢, 再拨一次等于给
            #     已经在吃力的机器加倍负载(见 tests/test_collect_probe.py)。
            _probe_trace(label, "timeout", exc)
            # ⚠ 2026-12-10: 远端**已经吐出指标**时, 那台机器是活的, 只是没跑完。
            #   实测事故: 站点没 WAN ⇒ macOS 的 `nc -z -w` 不约束 connect(实测 75.09s)
            #   ⇒ 远端脚本卡住 ⇒ 40s 预算耗尽 ⇒ 采集器把 4 台**活着的**机器判成 down
            #   (连中枢自己都是 down/local:超时)。⇒ ⇒ 超时不再等于宕机。
            #   ⚠ 但也**不许折成"全绿"**(AGENTS.md: 读不到 ≠ 没有)⇒ ⇒ 未取到的指标不输出
            #   (parse_probe 对缺项留空, 不折成 0)⇒ ⇒ 同时必须把**覆盖率**一起报出来。
            partial = _partial_probe_result(label, exc.stdout, t0)
            if partial is not None:
                return partial
            return {"state": "down", "observation_result": "timeout", "reason": f"{label}: 超时"}
        if r.returncode == 0 or "os=" in r.stdout:
            break
        err, endpoint = ssh_failure(r.stderr, r.returncode)
        timed_out = ssh_connect_timed_out(err)
        no_route = ssh_connect_no_route(err)
        retry = (attempt + 1 < attempts and classify_failure(err) != "noaccess"
                 and (timed_out or no_route))
        if not retry:
            break
        if timed_out and endpoint:
            warm_tailscale_path(endpoint)
        if no_route:
            time.sleep(NOROUTE_RETRY_PAUSE_S)
        if name is not None:
            dial = direct_lab_dial(name)
            if no_route or dial is not None:
                warm = prepare_lan_connect(name)
            if dial is not None:
                helper = ensure_lab_connect()
                if helper is not None:
                    cmd = [cmd[0], "-o", f"ProxyCommand=/usr/bin/python3 {shlex.quote(str(helper))} %h %p",
                           *cmd[1:]]
    if r.returncode != 0 and "os=" not in r.stdout:
        if name is not None and (dial is not None or warm is not None):
            _lan_trace(name, warm, err)
        state = classify_failure(err)
        reason = f"{label}: {err}"
        # ⚠ 2026-12-22 §0.91: SSH 不通 ≠ 机器宕机。control-01 的入站 TCP 被 macOS
        #   应用防火墙 stealth 丢掉(22/80/443/5900 全 closed), 但 tailscale ping
        #   3/3 通、BackendState=Running ⇒ 判 down 是假告警(实测连续 890 次)。
        #   只在「传输类失败」时补一次 tailnet 判活: ping 通 ⇒ 对端有响应,
        #   归入 noaccess(不可达类, 下游已特殊处理), 而不是 down(宕机)。
        if state == "down" and endpoint and tailnet_alive(endpoint):
            state = "noaccess"
            reason = f"{label}: SSH 不通但 tailscale ping 通(机器可达, 采集通道被挡)"
        return {"state": state, "reason": reason}
    result = {"state": "up", "probe_ms": round((time.time() - t0) * 1000), **parse_probe(r.stdout)}
    if nas_probe:
        result["nas_storage"] = parse_nas_storage(r.stdout)
    return result


def _observer_file(path: Path) -> Path:
    if not re.fullmatch(r"/[A-Za-z0-9/._-]+", str(path)):
        raise ValueError("观察者文件必须使用规范的本机绝对路径")
    _check_observer_file(path.lstat())
    try:
        resolved = path.resolve(strict=True)
    except RuntimeError as exc:  # Python 3.11–3.12 将符号链接环报为 RuntimeError。
        raise ValueError("观察者文件路径不可解析") from exc
    if resolved != path:
        raise ValueError("观察者文件必须使用规范的本机绝对路径")
    return path


def _check_observer_file(info: os.stat_result) -> None:
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("观察者文件必须是本用户私有的普通文件")


def _observer_text(path: Path) -> str:
    fd = os.open(_observer_file(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, encoding="ascii") as handle:
        _check_observer_file(os.fstat(handle.fileno()))
        text = handle.read(4097)
    if len(text) > 4096:
        raise ValueError("观察者配置文件超出大小限制")
    return text


def _observer_identity(path: Path, expected_name: str = I9_KEY_NAME) -> Path:
    key = _observer_file(path)
    key_stat = key.lstat()
    if key.name != expected_name or key_stat.st_nlink != 1 or not key_stat.st_mode & stat.S_IRUSR:
        raise ValueError("必须使用独占且可读的观察者身份文件")
    for parent in key.parents:
        info = parent.lstat()
        system_temp = (parent in (Path("/tmp"), Path("/private/tmp"))
                       and info.st_uid == 0 and info.st_mode & stat.S_ISVTX)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.getuid())
                or (info.st_mode & 0o022 and not system_temp)):
            raise ValueError("观察者身份文件的路径允许其它用户替换")
    return key


def load_i9_observer(profile_path: Path, host: dict) -> dict:
    if (host.get("id"), host.get("tailnet_ip"), host.get("os"),
            host.get("status")) != (I9_ID, I9_TAILNET, "linux", "active"):
        raise ValueError("i9 清单身份、地址或纳管状态与观察配置不符")
    return _load_fixed_observer_profile(profile_path, user=I9_OBSERVER, alias=I9_TAILNET,
                                        key_name=I9_KEY_NAME, fingerprint=I9_HOST_FINGERPRINT)


def _load_fixed_observer_profile(profile_path: Path, *, user: str, alias: str,
                                 key_name: str, fingerprint: str) -> dict:
    profile = json.loads(_observer_text(profile_path))
    if (not isinstance(profile, dict)
            or set(profile) != {"collector", "user", "identity_file", "known_hosts_file"}
            or not all(isinstance(value, str) and value for value in profile.values())
            or profile["collector"] != I9_COLLECTOR or profile["user"] != user):
        raise ValueError("观察者配置与 M4 的专用采集账号不符")
    key = _observer_identity(Path(profile["identity_file"]), key_name)
    lines = _observer_text(Path(profile["known_hosts_file"])).splitlines()
    fields = lines[0].split() if len(lines) == 1 else []
    if len(fields) != 3 or fields[:2] != [alias, "ssh-ed25519"]:
        raise ValueError("known_hosts 必须仅含固定 ED25519 主机密钥")
    digest = base64.b64encode(hashlib.sha256(base64.b64decode(fields[2], validate=True)).digest())
    if digest.decode().rstrip("=") != fingerprint:
        raise ValueError("观察者目标主机密钥指纹不符")
    return {"identity_file": str(key), "host_key_line": " ".join(fields) + "\n"}


def project_observer_net_counters(raw: dict, result: dict) -> None:
    pair = [raw.get(key, "") for key in I9_NET_COUNTERS]
    marker = raw.get("net_counter_format")
    if not any(pair) and marker is None:
        state = "missing"
    elif (marker not in (None, "u64-exact")
          or not all(re.fullmatch(r"0|[1-9][0-9]{0,19}", value)
                     and int(value) <= 2**64 - 1 for value in pair)):
        state = "invalid_format"
    elif marker is None:
        # v1 的 awk 汇总可能已舍入；即使输出看起来是整数，也不能作精确字节数。
        state = "unverified_v1"
    else:
        state = "verified"
        result.update(zip(I9_NET_COUNTERS, map(int, pair)))
    result["observer_net_counters_state"] = state


def parse_i9_observer(text: str) -> dict:
    if len(text) > 4096:
        raise ValueError("output too large")
    raw = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if not sep or key in raw or key not in I9_REQUIRED | I9_OPTIONAL:
            raise ValueError("unknown or duplicate output field")
        raw[key] = value
    if not I9_REQUIRED <= raw.keys() or raw["os"] != "Linux":
        raise ValueError("missing Linux metrics")
    respire_ready = raw.pop("respire_ready", None)
    if respire_ready is not None and respire_ready not in {"ready", "unready", "unavailable", "invalid"}:
        raise ValueError("invalid respire_ready")
    ints = {"cores", "mem_total_kb", "mem_avail_kb", "uptime_s"}
    percents = {"disk_pct", "cpu_pct", "swap_pct"}
    for key, value in raw.items():
        if key == "os" or key in I9_NET_FIELDS:
            continue
        if key == "v6_addr":
            if value:
                ipaddress.IPv6Address(value)
            continue
        if key == "pwauth":
            if value not in {"0", "1"}:
                raise ValueError("invalid pwauth")
            continue
        if not value and key in I9_OPTIONAL:
            continue
        if key in ints and not re.fullmatch(r"[0-9]+", value):
            raise ValueError("invalid integer metric")
        num = float(value)
        if not math.isfinite(num) or num < 0 or (key in percents and num > 100) or num > 2**64:
            raise ValueError("metric out of range")
        if key == "temp_c" and not 0 < num < 120:
            raise ValueError("invalid temperature")
    if (int(raw["cores"]) < 1 or int(raw["mem_total_kb"]) < 1
            or int(raw["mem_avail_kb"]) > int(raw["mem_total_kb"])):
        raise ValueError("impossible Linux metrics")
    result = parse_probe("\n".join(f"{key}={value}" for key, value in raw.items() if key not in I9_NET_FIELDS))
    project_observer_net_counters(raw, result)
    pwauth = raw.get("pwauth")
    result["observer_pwauth_state"] = {"0": "disabled", "1": "enabled"}.get(pwauth, "missing")
    if pwauth is not None:
        result["pwauth"] = int(pwauth)
    if respire_ready is None:
        result["observer_respire_state"] = "missing"
    else:
        result["respire_ready"] = respire_ready
    return result


def _run_i9_observer(profile: dict) -> subprocess.CompletedProcess[str]:
    return _run_fixed_observer(profile, alias=I9_TAILNET, address=I9_TAILNET,
                               user=I9_OBSERVER, command="fleet-probe-v1", deadline=15)


def _run_fixed_observer(profile: dict, *, alias: str, address: str, user: str,
                        command: str, deadline: int, port: int = 22,
                        source: str | None = None,
                        connect_timeout: int = 5) -> subprocess.CompletedProcess[str]:
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("固定观察者 SSH 端口无效")
    # ⚠ ConnectTimeout 只约束**连接/握手**阶段(拿到 banner 之前), 不约束命令执行时长;
    #   命令阶段的上限是 subprocess 的 deadline ⇒ 两个预算要分开给。
    if type(connect_timeout) is not int or not 1 <= connect_timeout <= 300:
        raise ValueError("固定观察者 SSH 连接超时无效")
    # SSH 只读取本轮已验的主机密钥记录。
    with tempfile.TemporaryDirectory(prefix="fleet-fixed-observer-", dir="/tmp") as directory:
        known = Path(directory) / "known_hosts"
        fd = os.open(known, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            handle.write(profile["host_key_line"])
        cmd = ["/usr/bin/ssh", "-F", "/dev/null", "-n", "-T",
               "-o", "BatchMode=yes", "-o", f"ConnectTimeout={connect_timeout}",
               "-o", "StrictHostKeyChecking=yes",
               "-o", f"HostKeyAlias={alias}", "-o", "HostKeyAlgorithms=ssh-ed25519",
               "-o", f"UserKnownHostsFile={known}", "-o", "GlobalKnownHostsFile=/dev/null",
               "-o", "CheckHostIP=no", "-o", "UpdateHostKeys=no", "-o", "VerifyHostKeyDNS=no",
               "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none", "-o", "PreferredAuthentications=publickey",
               "-o", "ControlMaster=no", "-o", "ControlPath=none", "-o", "ControlPersist=no",
               "-o", "ClearAllForwardings=yes", "-o", "ForwardAgent=no", "-o", "ForwardX11=no"]
        if source is not None:
            cmd.extend(("-b", str(ipaddress.IPv4Address(source))))
        if port != 22:
            cmd.extend(("-p", str(port)))
        cmd.extend(("-i", profile["identity_file"], f"{user}@{address}", command))
        return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="ascii", errors="replace", timeout=deadline)


def probe_i9_observer(profile: dict) -> dict:
    started = time.monotonic()
    try:
        r = _run_i9_observer(profile)
    except subprocess.TimeoutExpired:
        return {"state": "down", "observation_result": "timeout", "reason": "i9 固定探针超时"}
    except OSError:
        return {"state": "noaccess", "reason": "i9 固定 SSH 客户端无法启动"}
    if r.returncode:
        if r.returncode == 255 and ssh_connect_timed_out(r.stderr):
            return {"state": "down", "observation_result": "timeout", "reason": "i9 固定 SSH 连接超时"}
        state = classify_failure(r.stderr) if r.returncode == 255 else "noaccess"
        return {"state": state, "observation_result": "error" if state == "down" else state,
                "reason": f"i9 固定 SSH 或探针未通过（退出码 {r.returncode}）"}
    try:
        metrics = parse_i9_observer(r.stdout)
    except (ValueError, OverflowError):
        return {"state": "noaccess", "observation_result": "bad_output",
                "reason": "i9 固定探针输出不符合约定"}
    return {"state": "up", "probe_ms": round((time.monotonic() - started) * 1000), **metrics}


def parse_studio_probe(text: str, now: float) -> dict:
    def unique_fields(items):
        fields = dict(items)
        if len(items) != len(fields):
            raise ValueError("Studio probe contains duplicate fields")
        return fields

    if not 0 < len(text) <= 512:
        raise ValueError("Studio probe output out of bounds")
    report = json.loads(text, object_pairs_hook=unique_fields)
    base_fields = {"schema", "host", "service", "readiness", "observed_at"}
    if (not isinstance(report, dict)
            or set(report) not in (base_fields, base_fields | {"model_volume"})
            or type(report["schema"]) is not int or report["schema"] != 1
            or report["host"] != STUDIO_ID or report["service"] != "omlx"
            or report["readiness"] not in ("ready", "unready", "unavailable", "invalid")
            or type(report["observed_at"]) not in (int, float)
            or not 0 < report["observed_at"] < math.inf
            or abs(report["observed_at"] - now) > 30):
        raise ValueError("Studio probe identity or sample outside contract")
    if "model_volume" in report and report["model_volume"] not in (
        "mounted", "absent", "wrong_volume", "unverified"
    ):
        raise ValueError("Studio Model volume status outside contract")
    return report


def _studio_observation(status: str, route: str = "none", *,
                        readiness: str = "unknown", observed_at: float | None = None) -> dict:
    return {
        "readiness": readiness, "status": status,
        "source": {"collector": I9_COLLECTOR, "transport": route, "probe": STUDIO_PROBE},
        "observed_at": time.time() if observed_at is None else observed_at,
    }


def _studio_connect_failure(stderr: str, target: str) -> bool:
    lower = stderr.lower()
    if any(marker in lower for marker in ("host key verification failed", "host identification has changed",
                                          "permission denied", "requested strict checking")):
        return False
    for line in stderr.splitlines():
        match = _SSH_CONNECT_ERROR.fullmatch(line.strip()) or _SSH_HANDSHAKE_TIMEOUT.fullmatch(line.strip())
        if match and match["host"] == target:
            return True
    return False


def probe_studio_service(h: dict) -> dict:
    if (h.get("id"), h.get("tailnet_ip"), h.get("lan_ip"), h.get("os"), h.get("status")) != (
        STUDIO_ID, STUDIO_TAILNET, STUDIO_LAN, "macos", "active"
    ):
        return _studio_observation("profile_invalid")
    try:
        profile = _load_fixed_observer_profile(
            state_dir() / "studio-omlx-observer-profile.json", user=STUDIO_USER,
            alias=STUDIO_TAILNET, key_name=STUDIO_KEY, fingerprint=STUDIO_HOST_FINGERPRINT,
        )
    except (OSError, ValueError, RecursionError):
        return _studio_observation("profile_invalid")
    for route, address in (("tailnet", STUDIO_TAILNET), ("office-lan", STUDIO_LAN)):
        try:
            result = _run_fixed_observer(profile, alias=STUDIO_TAILNET, address=address,
                                         user=STUDIO_USER, command=STUDIO_PROBE, deadline=18)
        except subprocess.TimeoutExpired:
            continue
        except OSError:
            return _studio_observation("unverified", route)
        if result.returncode:
            if result.returncode == 255 and _studio_connect_failure(result.stderr, address):
                continue
            return _studio_observation("unverified", route)
        try:
            report = parse_studio_probe(result.stdout, time.time())
        except (ValueError, OverflowError, RecursionError):
            return _studio_observation("bad_output", route)
        observation = _studio_observation("success", route, readiness=report["readiness"],
                                          observed_at=report["observed_at"])
        if "model_volume" in report:
            observation["model_volume"] = report["model_volume"]
        return observation
    return _studio_observation("transport_unavailable")



def parse_omo_health_refresh(obj, observed_at):
    """验证来源固定的状态枚举及可公开的证据字段。"""
    unavailable = {"worker_timeout", "worker_unavailable", "worker_invalid"}
    error = {"status": "bad_output", "owner": SCHEDULER_ID}
    if not isinstance(obj, dict):
        return error
    if set(obj) == {"reason"} and isinstance(obj["reason"], str) and obj["reason"] in unavailable:
        return {"status": "unverified", "owner": SCHEDULER_ID, "reason": obj["reason"]}
    expected = {"schema", "source", "observed_at", "status", "launchd", "uv", "matrix", "log"}
    if (set(obj) != expected or obj["schema"] != "work-agent.omo-health-refresh-preflight/v1"
            or obj["source"] != SCHEDULER_ID or type(obj["observed_at"]) is not int
            or not 0 <= obj["observed_at"] - observed_at <= 15
            or obj["status"] not in ("BLOCKED", "UNVERIFIED")):
        return error
    launchd, matrix, log = obj["launchd"], obj["matrix"], obj["log"]
    if any(not isinstance(part, dict) for part in (launchd, matrix, log)):
        return error
    launchd_state = launchd.get("state")
    if (launchd_state == "EXPECTED_ENTRYPOINT"
            and (set(launchd) != {"state", "last_exit_code", "state_root", "audit_path_explicit"}
                 or launchd["state_root"] not in ("EXPECTED_EXPLICIT", "DIFFERENT_EXPLICIT", "NOT_EXPLICIT")
                 or type(launchd["audit_path_explicit"]) is not bool)):
        return error
    if (launchd_state != "EXPECTED_ENTRYPOINT"
            and (launchd_state not in ("PROFILE_UNVERIFIED", "UNREADABLE")
                 or set(launchd) != {"state", "last_exit_code"} or launchd["last_exit_code"] is not None)):
        return error
    last_exit = launchd["last_exit_code"]
    if last_exit is not None and (type(last_exit) is not int or not -(2**31) <= last_exit < 2**31):
        return error
    uv = obj["uv"]
    if uv not in ("NOT_CHECKED", "PATH_UNVERIFIED", "EXECUTABLE_FOUND", "DEPENDENCY_UNAVAILABLE"):
        return error
    matrix_state = matrix.get("state")
    if matrix_state == "SOURCE_UNVERIFIED":
        if (set(matrix) != {"state", "size_bytes", "file_mtime"}
                or type(matrix["size_bytes"]) is not int or not 0 < matrix["size_bytes"] < 2**63
                or type(matrix["file_mtime"]) is not int or not 0 <= matrix["file_mtime"] < 2**63):
            return error
    elif (set(matrix) != {"state"} or matrix_state not in ("NOT_CHECKED", "BINDING_UNVERIFIED",
          "SOURCE_MISSING", "SOURCE_EMPTY", "SOURCE_IDENTITY_REJECTED")):
        return error
    log_state = log.get("state")
    if log_state in ("NOT_CHECKED", "LOG_MISSING", "LOG_IDENTITY_REJECTED"):
        if set(log) != {"state"}:
            return error
    elif (set(log) != {"state", "file_mtime", "tail_pair_count"}
            or log_state not in ("NO_KNOWN_RESULT", "LOG_INCOMPLETE", "LOG_CLOCK_UNVERIFIED", "LOG_STALE",
                  "NONZERO_UPDATE_REPORTED", "FALSE_SUCCESS_RECENT", "FALSE_SUCCESS_STALE",
                  "ZERO_UPDATE_UNEXPLAINED")
            or type(log["file_mtime"]) is not int or not 0 <= log["file_mtime"] < 2**63
            or type(log["tail_pair_count"]) is not int or not 0 <= log["tail_pair_count"] <= 2048):
        return error
    unchecked = tuple(state == "NOT_CHECKED" for state in (uv, matrix_state, log_state))
    if any(unchecked) if launchd_state == "EXPECTED_ENTRYPOINT" else not all(unchecked):
        return error
    if log_state == "FALSE_SUCCESS_RECENT" and (
            log["tail_pair_count"] < 1 or not -31 <= obj["observed_at"] - log["file_mtime"] <= 4501):
        return error
    blocked = (uv == "DEPENDENCY_UNAVAILABLE"
               or matrix_state in ("SOURCE_MISSING", "SOURCE_EMPTY", "SOURCE_IDENTITY_REJECTED")
               or log_state == "FALSE_SUCCESS_RECENT" or last_exit not in (None, 0))
    if obj["status"] != ("BLOCKED" if blocked else "UNVERIFIED"):
        return error
    return {"status": "blocked" if blocked else "unverified", "owner": SCHEDULER_ID,
            "observed_at": obj["observed_at"], "transport": "tailnet",
            "launchd": launchd, "uv": uv, "matrix": matrix, "log": log}

def parse_scheduler_readiness(text: str, now: float) -> dict:
    def unique(items):
        result = dict(items)
        if len(result) != len(items):
            raise ValueError("duplicate scheduler readiness field")
        return result

    if not 0 < len(text) <= 1536:
        raise ValueError("scheduler readiness output out of bounds")
    d = json.loads(text, object_pairs_hook=unique)
    expected = {"schema", "source", "observed_at", "agent_ticks", "last_tick",
                "resident_dispatcher", "resident_queue"}
    if not isinstance(d, dict):
        raise ValueError("invalid scheduler readiness envelope")
    v2 = d.get("schema") == SCHEDULER_SCHEMA_V2
    if v2:
        expected.add("omo_health_refresh")
    if "resident_scheduler" in d:
        expected.add("resident_scheduler")
    if set(d) != expected or (not v2 and len(text) > 768):
        raise ValueError("invalid scheduler readiness envelope")
    if (d["schema"] not in (SCHEDULER_SCHEMA, SCHEDULER_SCHEMA_V2) or d["source"] != SCHEDULER_ID
            or type(d["observed_at"]) is not int or abs(d["observed_at"] - now) > 90
            or d["agent_ticks"] not in ("FRESH", "DEGRADED", "STALE", "NOT_RUNNING", "UNVERIFIED")
            or d["resident_dispatcher"] not in ("NOT_OBSERVED", "PROCESS_OBSERVED", "MULTIPLE", "UNVERIFIED")
            or d["resident_queue"] not in ("NOT_INITIALIZED", "PRESENT", "UNVERIFIED")):
        raise ValueError("invalid scheduler identity or observation")
    tick = d["last_tick"]
    if tick is None:
        if d["agent_ticks"] != "UNVERIFIED":
            raise ValueError("reported tick state requires actual sample")
    elif (not isinstance(tick, dict) or set(tick) != {"sample_at","agents","ok","failed"}
          or any(type(v) is not int or v < 0 for v in tick.values())
          or not 0 <= d["observed_at"] - tick["sample_at"] <= 30 * 86400
          or not 0 < tick["agents"] <= 1000
          or tick["ok"] + tick["failed"] != tick["agents"]
          or (d["agent_ticks"] == "FRESH" and (tick["failed"] or d["observed_at"] - tick["sample_at"] > 660))
          or (d["agent_ticks"] == "DEGRADED" and (not tick["failed"] or d["observed_at"] - tick["sample_at"] > 660))
          or (d["agent_ticks"] == "STALE" and d["observed_at"] - tick["sample_at"] <= 660)):
        raise ValueError("invalid scheduler tick evidence")
    if "resident_scheduler" in d:
        scheduler = d["resident_scheduler"]
        valid = False
        if isinstance(scheduler, dict) and set(scheduler) == {"state", "elapsed_seconds"}:
            state, elapsed = scheduler["state"], scheduler["elapsed_seconds"]
            valid = ((state in ("OVERDUE", "RUNNING") and type(elapsed) is int and 0 <= elapsed < 2**53)
                     or (state in ("IDLE", "UNVERIFIED") and elapsed is None))
        if not valid:
            d["resident_scheduler"] = {"state": "UNVERIFIED", "elapsed_seconds": None}
    if v2:
        d["schema"] = SCHEDULER_SCHEMA
        d["omo_health_refresh"] = parse_omo_health_refresh(d["omo_health_refresh"], d["observed_at"])
    return d


def observe_scheduler(h: dict) -> dict:
    if (h.get("id"), h.get("tailnet_ip"), h.get("os"), h.get("status")) != (
        SCHEDULER_ID, SCHEDULER_TAILNET, "macos", "active"
    ):
        return {"status":"profile_invalid"}
    try:
        profile = _load_fixed_observer_profile(state_dir() / "omo-scheduler-observer-profile.json",
            user=SCHEDULER_USER, alias=SCHEDULER_TAILNET, key_name=SCHEDULER_KEY,
            fingerprint=SCHEDULER_FINGERPRINT)
    except (OSError, ValueError, RecursionError):
        return {"status":"profile_invalid"}
    try:
        result = _run_fixed_observer(profile, alias=SCHEDULER_TAILNET, address=SCHEDULER_TAILNET,
                                     user=SCHEDULER_USER, command=SCHEDULER_PROBE, deadline=10)
    except subprocess.TimeoutExpired:
        return {"status":"transport_unavailable"}
    except OSError:
        return {"status":"unverified"}
    if result.returncode:
        classification = "transport_unavailable" if result.returncode == 255 and _studio_connect_failure(
            result.stderr, SCHEDULER_TAILNET) else "unverified"
        return {"status":classification}
    try:
        return {"status":"observed","transport":"tailnet",**parse_scheduler_readiness(result.stdout,time.time())}
    except (ValueError, TypeError, OverflowError, RecursionError):
        return {"status":"bad_output"}


def _vps_observer_target(host_id: str) -> tuple[str, int, str]:
    if not isinstance(host_id, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", host_id):
        raise ValueError("VPS 节点标识无效")
    try:
        address, port, fingerprint = VPS_OBSERVER_TARGETS[host_id]
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("VPS 固定观察者目标无效") from exc
    if (not isinstance(address, str) or "%" in address
            or type(port) is not int or not 1 <= port <= 65535
            or not isinstance(fingerprint, str) or not re.fullmatch(r"[A-Za-z0-9+/]{43}", fingerprint)):
        raise ValueError("VPS 固定观察者目标无效")
    ipaddress.ip_address(address)
    return address, port, fingerprint


def load_vps_observer(profile_path: Path, host: dict) -> dict:
    host_id = host.get("id")
    expected = {"zone": "cloud", "role": "vps", "os": "linux", "reach": "alias", "ssh_alias": host_id}
    if host_id == "tencent-light-01":
        address, _, _ = _vps_observer_target(host_id)
        expected.update(reach="lan", lan_ip=address)
    if host.get("status") not in ("active", "optional"):
        raise ValueError("VPS 清单身份、角色或访问别名与观察配置不符: "
                         f"status(期望 active/optional, 实得 {host.get('status')!r})")
    # ⚠ 2026-12-10(台账 §0.36/§0.41): 原来这里只抛一句「与观察配置不符」⇒ ⇒ 现场看到
    #   这句话**无法判断**是哪个字段不合约、期望值是多少 ⇒ ⇒ 每次都要再查一遍清单。
    #   ⇒ ⇒ 现在逐字段点名(期望 vs 实得)⇒ ⇒ 报错本身就是可执行的修复指令。
    mismatched = [f"{key}(期望 {value!r}, 实得 {host.get(key)!r})"
                  for key, value in expected.items() if host.get(key) != value]
    if mismatched:
        raise ValueError("VPS 清单身份、角色或访问别名与观察配置不符: " + "、".join(mismatched))
    _, _, fingerprint = _vps_observer_target(host_id)
    return _load_fixed_observer_profile(
        profile_path, user=VPS_OBSERVER_USER, alias=f"{host_id}-observer",
        key_name=f"id_ed25519_fleet_vps_{host_id.replace('-', '_')}", fingerprint=fingerprint,
    )


def parse_vps_observer(text: str) -> dict:
    if len(text) > 4096:
        raise ValueError("output too large")
    required = I9_REQUIRED | I9_NET_FIELDS | VPS_DERP_FIELDS | {"pwauth"}
    allowed = required | (I9_OPTIONAL - {"respire_ready"}) | VPS_SECURITY_FIELDS
    raw = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if not sep or key in raw or key not in allowed:
            raise ValueError("unknown or duplicate VPS output field")
        raw[key] = value
    if not required <= raw.keys():
        raise ValueError("missing VPS metrics")
    if any(raw[key] not in {"0", "1"} for key in VPS_DERP_FIELDS):
        raise ValueError("invalid DERP status")
    if "f2b" in raw and raw["f2b"] not in {"up", "down"}:
        raise ValueError("invalid fail2ban status")
    for counter in ("sshbrute_today", "sshbrute_10m"):
        value = raw.get(counter)
        if value is not None and (
                not re.fullmatch(r"0|[1-9][0-9]{0,19}", value) or int(value) > 2**64 - 1):
            raise ValueError("invalid failed SSH login count")
    linux = "\n".join(
        f"{key}={value}" for key, value in raw.items()
        if key not in VPS_DERP_FIELDS | VPS_SECURITY_FIELDS
    )
    result = parse_i9_observer(linux)
    if result["observer_net_counters_state"] != "verified":
        raise ValueError("VPS network counters must be exact unsigned integers")
    result.pop("observer_respire_state", None)
    result.update({key: int(raw[key]) for key in sorted(VPS_DERP_FIELDS)})
    if "f2b" in raw:
        result["f2b"] = raw["f2b"]
    for counter in ("sshbrute_today", "sshbrute_10m"):
        if counter in raw:
            result[counter] = int(raw[counter])
    return result


# ⚠⚠⚥ 「节点活着但数据面不通」必须与「机器真挂了」分开(台账 §0.69 §三 ③ / §0.73)。
#   判据: `tailscale ping` 走的是**控制面**的 disco 探测 ⇒ ⇒ 即使 TCP 22 在数据面上不通,
#   它也能证明节点**在 tailnet 里活着** ⇒ ⇒ 这一条就能把「跨区 DERP 中继路径不可达」
#   与「机器宕机」分开。
#   实测(2026-12-11 00:0x, 中枢侧): aly → `pong from cloud-vps-05 via DERP(iad) in 219ms`;
#   bj-aly → `pong from cloud-vps-04 via DERP(nue) in 682ms`; 而同一时刻两者 TCP 22 都不通
#   ⇒⇒ 机器活着, 断的是 SSH 数据面(跨区 DERP 互连那一跳)。
#   ⚠ 单次 ping 会抖(实测 `--c 1 --timeout 8s` 对 bj-aly 超时, 默认多次却 682ms 通)
#   ⇒⇒ 必须多试几次; 实测 `--c 3 --timeout 5s` 两台各 3/3 通, 耗时 ~1.5~2.0s。
#   ⚠ 「读不到 ≠ 没有」: ping 跑不起来 / 输出看不懂 / 全部超时 ⇒ ⇒ 一律判「不知道」
#   ⇒ ⇒ 不许拿它说「节点在线」, 也不许拿它说「节点已死」。
TAILSCALE_PING_COUNT = 3
TAILSCALE_PING_TIMEOUT_S = 5
TAILSCALE_PING_DEADLINE = 18
TAILSCALE_BIN_CANDIDATES = (
    "/opt/homebrew/bin/tailscale",
    "/usr/local/bin/tailscale",
    "/usr/bin/tailscale",
    "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
)


def _tailscale_bin() -> str | None:
    """找 tailscale 可执行文件(固定路径优先, 再扫 PATH)。找不到 ⇒ None。"""
    for cand in TAILSCALE_BIN_CANDIDATES:
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if not d:
            continue
        p = os.path.join(d, "tailscale")
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


# ⚠⚠⚥ tailscaled 的 socket 路径**因机器而异**, 而 CLI 的**默认值往往不是它**。
#   实测(2026-12-11 00:2x, 中枢): 中枢的 tailscaled 是
#     `/opt/homebrew/bin/tailscaled --socket=/var/run/tailscale.brew.sock`
#   而 CLI 默认去找 `/var/run/tailscaled.socket`(不存在)⇒⇒ **cron 环境(非交互、无
#   shell 别名)里 tailscale ping 直接连不上 daemon** ⇒⇒ 判据会静默退化成「不知道」。
#   ⚠ 交互式 ssh 里能通, 是因为 `~/.zshrc` 里有
#     `alias tailscale="tailscale --socket=/var/run/tailscale.brew.sock"`
#     ⇒⇒ **别名只活在交互 shell 里, cron 拿不到** ⇒⇒ 绝不许依赖别名。
# ⇒ ⇒ 所以这里**显式**解析 socket: 环境变量优先, 再按候选清单取第一个**真实存在**的。
TAILSCALE_SOCKET_CANDIDATES = (
    "/var/run/tailscale.brew.sock",     # Homebrew(macOS)
    "/run/tailscale/tailscaled.sock",   # systemd(常见 Linux)
    "/var/run/tailscaled/tailscaled.sock",
    "/var/run/tailscaled.socket",       # 传统默认
)


def _tailscale_socket() -> str | None:
    """要用的 tailscaled socket 路径。None ⇒ 用 CLI 自己的默认值。

    ⚠ 判据是「这个路径**真的存在**且是个 socket」⇒ ⇒ 不猜、不认别名、不认文档。
    """
    env = os.environ.get("TAILSCALE_SOCKET") or ""
    if env:
        return env
    for cand in TAILSCALE_SOCKET_CANDIDATES:
        try:
            if stat.S_ISSOCK(os.stat(cand).st_mode):
                return cand
        except OSError:
            continue
    return None


def _run_tailscale_ping(address: str) -> subprocess.CompletedProcess:
    """跑一次 tailscale ping(独立成函数 ⇒ ⇒ 单测可替换, 不碰真机)。"""
    binp = _tailscale_bin()
    if not binp:
        raise OSError("本机没有 tailscale 命令")
    cmd = [binp]
    sock = _tailscale_socket()
    if sock:
        cmd += ["--socket", sock]
    cmd += ["ping", "--c", str(TAILSCALE_PING_COUNT),
            "--timeout", f"{TAILSCALE_PING_TIMEOUT_S}s", address]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=TAILSCALE_PING_DEADLINE)


def tailnet_node_alive(address: str | None) -> tuple[bool | None, str]:
    """tailnet 节点是否**在控制面里活着**。返回 (alive, detail)。

    alive=True  ⇒ 节点在线(机器没挂), 只是 SSH 数据面不通 ⇒ ⇒ 归「中继路径不可达」
    alive=False ⇒ tailnet 里**根本没有**这个节点(真掉了)
    alive=None  ⇒ **判不出来**(ping 跑不起来 / 输出看不懂 / 全部超时)
                  ⇒ ⇒ 「读不到 ≠ 没有」⇒ ⇒ 调用方**不许**据此说节点在线, 也不许说它死了
    """
    if not address:
        return None, "无 tailnet 地址"
    try:
        proc = _run_tailscale_ping(address)
    except subprocess.TimeoutExpired:
        return None, "tailscale ping 超时(判不了存活)"
    except OSError as exc:
        return None, f"tailscale ping 起不来: {exc}"
    out = ((proc.stdout or "") + " " + (proc.stderr or "")).strip()
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    detail = lines[0][:120] if lines else ""
    low = out.lower()
    if "pong from" in low:
        return True, detail
    if "no matching peer" in low or "no such node" in low:
        return False, detail or "no matching peer"
    # ⚠ 其余一律「判不出来」⇒ ⇒ 保持 fail-closed(证据不足不许下结论)
    return None, detail or "tailscale ping 输出无法判定"


def _vps_observer_tailnet_address(host_id: str) -> str | None:
    """云 VPS 的 tailnet 地址(无对应节点 ⇒ None)。只认 IPv4 字面量。"""
    address = VPS_OBSERVER_TAILNET_TARGETS.get(host_id)
    if not isinstance(address, str):
        return None
    try:
        ipaddress.IPv4Address(address)
    except ValueError:
        return None
    return address


def _run_vps_observer_tailnet(profile: dict, host_id: str):
    """直连公网 IP 不可达时的回落通道: 走 tailnet, 但**同一把钉死指纹**照旧生效。

    ⇒ ⇒ 身份不靠"这张表写对了"来保证, 而靠主机键指纹全等 ⇒ ⇒ 表写错 ⇒ ssh 直接拒 ⇒ fail-closed。

    ⚠ 要重试(实测): tailnet 路径到部分云 VPS 是**抖的** —— 2026-12-10 中枢侧同一台
    hk-vm, 手动连 3/3 通, 而采集那一轮就超时; 而 aly / bj-aly 有时连 TCP 都建不上
    (DERP 中继抖动 + 对端 tailscaled 的可达性)⇒ ⇒ 单次尝试会把**可用**的节点误判成 down。
    ⇒ ⇒ 回落最多试 2 次(每次 deadline 12s), 两次都失败才算这条路不通。

    返回 (reply | None, kind): kind ∈ {"ok", "no_peer", "timeout", "auth", "other"} ⇒⇒
    调用方据此写**精确**的原因(不许笼统说"两条路都不通" —— 那是不实描述)。
    """
    address = _vps_observer_tailnet_address(host_id)
    if address is None:
        return None, "no_peer"
    kind = "other"
    for attempt in range(2):
        try:
            reply = _run_fixed_observer(profile, alias=f"{host_id}-observer", address=address,
                                       user=VPS_OBSERVER_USER, command=VPS_OBSERVER_COMMAND,
                                       deadline=VPS_TAILNET_DEADLINE,
                                       connect_timeout=VPS_TAILNET_CONNECT_TIMEOUT)
        except subprocess.TimeoutExpired:
            kind = "timeout"
            continue
        except OSError:
            kind = "other"
            continue
        if reply.returncode == 0:
            return reply, "ok"
        reason = ""
        if reply.returncode == 255:
            reason, _ = ssh_failure(reply.stderr, reply.returncode)
        if "permission denied" in reason.lower():
            return reply, "auth"          # 认证问题重试也没用 ⇒ 立刻收手
        # ⚠⚠⚥ **握手阶段**超时(连 banner 都没拿到)与「连上了但探针没跑完」是两种故障面
        #   ⇒⇒ 原因文案必须分开写, 否则运维会去查错方向(以为机器挂了, 其实路径慢)。
        #   ⚠ 必须看**原始 stderr**: ssh 的真实输出是两行 ——
        #     "Connection timed out during banner exchange"
        #     "Connection to <ip> port 22 timed out"
        #   而 ssh_failure() 的口径是「取最后一条可识别的错误」⇒⇒ 归一化后
        #   banner 这一层信息**会被抹掉** ⇒⇒ 只看归一化的 reason 永远认不出握手超时。
        if "banner exchange" in (reply.stderr or "").lower():
            kind = "banner"
        elif ssh_connect_timed_out(reason) or ssh_connect_no_route(reason):
            kind = "timeout"
        else:
            kind = "other"
    return None, kind


def probe_vps_observer(profile: dict, *, host_id: str = "tencent-sh") -> dict:
    started = time.monotonic()
    try:
        address, port, _ = _vps_observer_target(host_id)
    except ValueError:
        return {"state": "noaccess", "observation_result": "profile_invalid",
                "reason": "VPS 固定观察者目标未通过校验"}
    transport = "ssh"
    reply = None
    public_timeout = False
    try:
        reply = _run_fixed_observer(
            profile, alias=f"{host_id}-observer", address=address,
            user=VPS_OBSERVER_USER, command=VPS_OBSERVER_COMMAND, deadline=VPS_PUBLIC_DEADLINE, port=port,
        )
    except subprocess.TimeoutExpired:
        reply = None
        public_timeout = True
    except OSError:
        return {"state": "noaccess", "reason": "VPS 固定 SSH 客户端无法启动"}
    tailnet_kind = None
    should_try_tailnet = public_timeout
    if not public_timeout and reply is not None and reply.returncode == 255:
        reason, _ = ssh_failure(reply.stderr, reply.returncode)
        # ⚠ 直连公网 IP 在「单位站点没 WAN」的视点下**必然**连不上 ⇒ ⇒ 改走 tailnet 路径。
        #   只在**连接层**失败时回落: 认证失败说明"对端在、只是不认这把钥匙" ⇒ ⇒ 换路也白搭。
        if ssh_connect_timed_out(reason) or ssh_connect_no_route(reason):
            should_try_tailnet = True
    if should_try_tailnet:
        # 2026-12-30 补：公网撞 subprocess deadline 超时(reply=None)此前直接绕过回落，同样应尝试 tailnet 路径。
        fallback, tailnet_kind = _run_vps_observer_tailnet(profile, host_id)
        if fallback is not None and fallback.returncode == 0:
            reply, transport = fallback, "tailnet"
        elif tailnet_kind in ("timeout", "banner"):
            # ⚠⚠⚥ **中继路径不可达 ≠ 机器宕机**(台账 §0.69 §三 ③ / §0.73)
            #   tailnet 也连不上时, 用**控制面**的 `tailscale ping` 判「节点还活着吗」:
            #   · pong ⇒⇒ 节点在线 ⇒⇒ 断的是 SSH 数据面(跨区 DERP 互连那一跳)
            #           ⇒⇒ 归「路径不可达」, 不许说成「机器挂了」(否则运维去查电和机器)
            #   · 判不出来 ⇒⇒ 保持 fail-closed(证据不足不许说节点在线)⇒⇒ 照旧报失联
            _addr = _vps_observer_tailnet_address(host_id)
            _alive, _detail = tailnet_node_alive(_addr)
            if _alive is True:
                return {"state": "down", "observation_result": "relay_unreachable",
                        "relay_unreachable": True,
                        "reason": ("tailnet 节点**在线**(tailscale ping 成功: " + _detail
                                   + ")⇒ ⇒ 但 SSH 数据面不可达 ⇒ ⇒ 跨区 DERP 中继路径问题, "
                                   + "**不是机器宕机**")}
    if reply is None:
        return {"state": "down", "observation_result": "timeout",
                "reason": (f"VPS 公网固定探针超预算({VPS_PUBLIC_DEADLINE}s)未跑完; "
                           + _vps_unreachable_reason(tailnet_kind))}
    if reply.returncode:
        if reply.returncode == 255:
            reason, _ = ssh_failure(reply.stderr, reply.returncode)
            if ssh_connect_timed_out(reason):
                return {"state": "down", "observation_result": "timeout",
                        "reason": "VPS 固定观察通道不可达: " + _vps_unreachable_reason(tailnet_kind)}
            state = classify_failure(reason)
        else:
            state = "noaccess"
        return {"state": state, "observation_result": "error" if state == "down" else state,
                "reason": f"VPS 固定 SSH 或探针未通过（退出码 {reply.returncode}）"}
    try:
        metrics = parse_vps_observer(reply.stdout)
    except (ValueError, OverflowError):
        return {"state": "noaccess", "observation_result": "bad_output",
                "reason": "VPS 固定探针输出不符合约定"}
    return {"state": "up", "probe_ms": round((time.monotonic() - started) * 1000),
            "observer_transport": transport, **metrics}


def _vps_unreachable_reason(kind: str | None) -> str:
    """直连公网 IP 不通时的**精确**原因(不写"两条路都不通"这种笼统话)。"""
    if kind is None:
        return "公网 IP 连接超时(未走 tailnet 回落)"
    if kind == "no_peer":
        return "公网 IP 连接超时; tailnet 无对应节点(回落不适用)"
    if kind == "auth":
        return "公网 IP 连接超时; tailnet 回落**认证被拒**(观察者公钥/权限问题)"
    if kind == "timeout":
        return "公网 IP 连接超时; tailnet 回落两次都超时(路径抖动或对端不可达)"
    if kind == "banner":
        return ("公网 IP 连接超时; tailnet 回落两次都在**握手阶段**超时"
                "(DERP 中继路径慢, banner 都没走完 ⇒ 对端可能是在的)")
    return "公网 IP 连接超时; tailnet 回落也失败"


def probe_official_vps(h: dict) -> dict:
    host_id = h["id"]
    try:
        profile = load_vps_observer(state_dir() / f"vps-{host_id}-observer-profile.json", h)
    except (OSError, ValueError, RecursionError) as exc:
        # ⚠ 2026-12-10(台账 §0.41): 原来这里把异常**整个丢掉**, reason 只写一句
        #   「VPS 专用采集配置缺失或未通过校验」⇒ ⇒ 现场看到这句话分不清是
        #   **清单口径**不合约 还是 **固定观察者的密钥/指纹**不对 ⇒ ⇒ 必须把原因带出来。
        detail = str(exc).strip()
        result = {"state": "noaccess", "observation_result": "profile_invalid",
                  "reason": ("VPS 专用采集配置缺失或未通过校验: " + detail) if detail
                            else "VPS 专用采集配置缺失或未通过校验"}
    else:
        result = probe_vps_observer(profile, host_id=host_id)
    result["observation_source"] = dict(VPS_OBSERVATION_SOURCE)
    # ⚠ 回落通道必须**可见**: 同一份指标, 走公网 IP 还是走 tailnet, 含义不同
    #   (tailnet = 这台 VPS 的观察是从单位站点侧经中继打过去的)⇒ ⇒ 记进 observation_source。
    if result.get("observer_transport"):
        result["observation_source"]["transport"] = result["observer_transport"]
    return result


def observe_tailnet_device_discovery() -> dict:
    config = local_config_dir() / "device-discovery" / "ssh"
    key = config.with_name("id_ed25519")
    known = config.with_name("known_hosts")
    for path in (config, key, known):
        try:
            data = path.lstat()
            if not stat.S_ISREG(data.st_mode) or data.st_uid != os.getuid() or stat.S_IMODE(data.st_mode) != 0o600:
                raise ValueError("invalid fixed SSH file")
        except (OSError, ValueError):
            return {**summarize_discovery(None, [], MOBILE_ENDPOINT_NAME), "transport": "none"}
    for route, address in (("lan", "192.168.77.31"), ("tailnet", "100.111.221.105")):
        target = f"tailnet-device-discovery-a-{route}"
        try:
            result = subprocess.run(
                ["/usr/bin/ssh", "-n", "-T", "-F", str(config), target, "tailnet-device-discovery-v1"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10,
            )
        except subprocess.TimeoutExpired:
            continue
        except OSError:
            break
        if result.returncode == 255 and _studio_connect_failure(result.stderr.decode("utf-8", "replace"), address):
            continue
        if result.returncode:
            break
        try:
            if len(result.stdout) > 4 * 1024 * 1024:
                raise ValueError("discovery packet exceeds limit")
            packet = json.loads(result.stdout)
        except (ValueError, RecursionError):
            packet = {}
        return {**summarize_discovery(packet, load_inventory(), MOBILE_ENDPOINT_NAME), "transport": route}
    return {**summarize_discovery(None, [], MOBILE_ENDPOINT_NAME), "transport": "none"}


def parse_worker_observer(text, parse_linux_security, *, require_f2b=True):
    """Use the existing Linux/VPS parser after validating worker network fields."""
    if not isinstance(text, str) or len(text) > 4096:
        raise ValueError("invalid worker output size")
    worker_bits = {"egress", "dns_poison_fail", "intranet_fail"}
    worker = {}
    base = []
    for line in text.splitlines():
        key, _, value = line.partition("=")
        if key not in worker_bits | {"egress_via"}:
            base.append(line)
            continue
        if key in worker:
            raise ValueError("duplicate worker metric")
        if key in worker_bits:
            if value not in {"0", "1"}:
                raise ValueError("invalid worker network result")
            worker[key] = value == "1" if key == "egress" else int(value)
        elif value == "direct":
            worker[key] = value
        else:
            canonical = str(ipaddress.IPv4Address(value))
            if canonical != value:
                raise ValueError("invalid worker route")
            worker[key] = canonical
    if not {"egress", "egress_via"} <= worker.keys():
        raise ValueError("missing worker egress metrics")
    result = parse_linux_security("\n".join(base))
    if require_f2b and "f2b" not in result:
        raise ValueError("missing bot-01 Fail2ban state")
    if not require_f2b and ("f2b" in result or "sshbrute_today" in result
                             or "sshbrute_10m" in result):
        raise ValueError("unexpected unavailable worker security metric")
    return {**result, **worker}

def load_bot01_observer(profile_path: Path, host: dict) -> dict:
    expected = {
        "id": BOT01_ID, "access_name": "unit-bot-01", "zone": "lab", "role": "worker",
        "os": "linux", "status": "active", "reach": "tailnet", "tailnet_ip": "100.99.63.14",
        "lan_ip": BOT01_LAN, "ssh_alias": BOT01_ID,
    }
    if any(host.get(key) != value for key, value in expected.items()):
        raise ValueError("bot-01 的实机、角色或有线地址与专用观测配置不符")
    return _load_fixed_observer_profile(
        profile_path, user=BOT01_OBSERVER, alias=BOT01_ALIAS,
        key_name=BOT01_KEY, fingerprint=BOT01_PIN,
    )


def _probe_bot01(profile: dict) -> dict:
    started = time.monotonic()
    try:
        reply = _run_fixed_observer(
            profile, alias=BOT01_ALIAS, address=BOT01_LAN, source=BOT01_SOURCE,
            user=BOT01_OBSERVER, command=BOT01_PROBE, deadline=30,
        )
    except subprocess.TimeoutExpired:
        return {"state": "down", "observation_result": "timeout", "reason": "工作节点固定探针超时"}
    except (OSError, ValueError):
        return {"state": "noaccess", "observation_result": "noaccess", "reason": "工作节点固定 SSH 无法启动"}
    if reply.returncode:
        if reply.returncode == 255:
            reason, _ = ssh_failure(reply.stderr, reply.returncode)
            if ssh_connect_timed_out(reason):
                return {"state": "down", "observation_result": "timeout", "reason": "工作节点 SSH 连接超时"}
            state = classify_failure(reason)
        else:
            state = "noaccess"
        return {"state": state, "observation_result": "error" if state == "down" else state,
                "reason": f"工作节点固定 SSH 或探针未通过（退出码 {reply.returncode}）"}
    try:
        metrics = parse_worker_observer(reply.stdout, parse_vps_observer)
    except (ValueError, OverflowError):
        return {"state": "noaccess", "observation_result": "bad_output", "reason": "工作节点输出不符合约定"}
    return {"state": "up", "probe_ms": round((time.monotonic() - started) * 1000), **metrics}


def probe_official_bot01(host: dict) -> dict:
    try:
        profile = load_bot01_observer(state_dir() / BOT01_PROFILE, host)
    except (OSError, ValueError, RecursionError):
        result = {"state": "noaccess", "observation_result": "profile_invalid",
                  "reason": "工作节点专用观测配置缺失或未通过校验"}
    else:
        result = _probe_bot01(profile)
    result["observation_source"] = {"collector": I9_COLLECTOR, "transport": "lan", "probe": BOT01_PROBE}
    return result



def _load_worker_wave_profile(host, asset):
    backup = asset in BACKUP_OBSERVER_TARGETS
    lan, tailnet, pin = (BACKUP_OBSERVER_TARGETS if backup else WORKER_WAVE_TARGETS)[asset]
    role = "backup" if backup else "worker"
    fields = {"id": asset, "zone": "lab", "role": role, "os": "linux", "status": "active",
              "reach": "tailnet", "access_name": f"unit-{asset}", "ssh_alias": asset,
              "lan_ip": lan, "tailnet_ip": tailnet}
    if any(host.get(key) != value for key, value in fields.items()):
        raise ValueError("工作节点实机身份与清单不符")
    return _load_fixed_observer_profile(
        state_dir() / f"{role}-{asset}-observer-profile.json",
        user=BACKUP_OBSERVER_USER if backup else BOT01_OBSERVER,
        alias=f"{asset}-observer", key_name=f"id_ed25519_fleet_{role}_{asset.replace('-', '_')}",
        fingerprint=pin,
    )


def _probe_worker_wave(host):
    asset = host["id"]
    backup = asset in BACKUP_OBSERVER_TARGETS
    lan, _, _ = (BACKUP_OBSERVER_TARGETS if backup else WORKER_WAVE_TARGETS)[asset]
    user = BACKUP_OBSERVER_USER if backup else BOT01_OBSERVER
    command = BACKUP_OBSERVER_COMMAND if backup else BOT01_PROBE
    provenance = {"collector": I9_COLLECTOR, "transport": "lan", "probe": command}
    started = time.monotonic()
    result = {"state": "noaccess"}
    try:
        profile = _load_worker_wave_profile(host, asset)
    except (OSError, ValueError, RecursionError):
        result.update(observation_result="profile_invalid", reason="工作节点专用观测配置缺失或未通过校验")
    else:
        try:
            reply = _run_fixed_observer(
                profile, alias=f"{asset}-observer", address=lan, source=BOT01_SOURCE,
                user=user, command=command, deadline=30,
            )
        except subprocess.TimeoutExpired:
            result.update(state="down", observation_result="timeout", reason="工作节点固定探针超时")
        except (OSError, ValueError):
            result.update(observation_result="noaccess", reason="工作节点固定 SSH 无法启动")
        else:
            if reply.returncode:
                if reply.returncode == 255:
                    reason, _ = ssh_failure(reply.stderr, reply.returncode)
                    result["state"] = classify_failure(reason)
                    result["observation_result"] = (
                        "timeout" if ssh_connect_timed_out(reason)
                        else "error" if result["state"] == "down" else result["state"]
                    )
                else:
                    result["observation_result"] = "noaccess"
                result["reason"] = f"工作节点固定 SSH 或探针未通过（退出码 {reply.returncode}）"
            else:
                try:
                    metrics = parse_worker_observer(reply.stdout, parse_vps_observer, require_f2b=False)
                except (ValueError, OverflowError):
                    result.update(observation_result="bad_output", reason="工作节点输出不符合约定")
                else:
                    result = {"state": "up", "probe_ms": round((time.monotonic() - started) * 1000), **metrics}
    result["observation_source"] = provenance
    return result


def parse_m4_parent_observation(raw: bytes, now: float) -> dict:
    unavailable = {"state": "UNAVAILABLE"}
    if len(raw) > 512:
        return unavailable
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return unavailable
    if (not isinstance(data, dict)
            or data.keys() != {"schema", "observer", "observed_at", "state", "parents"}
            or type(data["schema"]) is not int or data["schema"] != 1
            or data["observer"] != "unit-mac-03" or data["state"] != "FRESH"
            or type(data["observed_at"]) not in (int, float)
            or not 0 <= now - data["observed_at"] <= 660
            or not isinstance(data["parents"], dict) or data["parents"].keys() != {"primary", "standby"}):
        return unavailable
    states = ("VERIFIED", "TIMEOUT", "ROUTE", "CONNECT_DENIED", "CONNECT_FAILED", "TLS_FAILED", "HTTP_FAILED")
    if any(value not in states for value in data["parents"].values()):
        return unavailable
    return data


def observe_m4_controlplane_parents() -> dict:
    script = Path.home() / ".local/state/work-agent/m4-parent-monitor/observe.py"
    try:
        result = subprocess.run(
            ["/opt/homebrew/bin/python3.13", "-I", "-B", str(script), "--read"],
            capture_output=True, check=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return {"state": "UNAVAILABLE"}
    return parse_m4_parent_observation(result.stdout, time.time())


def parse_model_archive_observation(raw: bytes, now: float) -> dict:
    unavailable = {"state": "UNAVAILABLE"}
    if len(raw) > 512:
        return unavailable
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return unavailable
    if (not isinstance(data, dict)
            or data.keys() != {"schema", "observer", "archive", "observed_at", "state"}
            or type(data["schema"]) is not int or data["schema"] != 1
            or data["observer"] != "unit-mac-03" or data["archive"] != "studio-model-minicpm5"
            or type(data["observed_at"]) not in (int, float)
            or not 0 <= now - data["observed_at"]
            or data["state"] not in ("VERIFIED", "MISSING", "IDENTITY", "METADATA", "DIGEST", "READ",
                                     "TRANSPORT", "STALE")):
        return unavailable
    if now - data["observed_at"] > 30 * 3600:
        return {**data, "state": "STALE"}
    return data


def observe_model_archive_integrity() -> dict:
    script = Path.home() / ".local/state/work-agent/model-archive-integrity/observe-nas.py"
    try:
        result = subprocess.run(
            ["/opt/homebrew/bin/python3.13", "-I", "-B", str(script), "--read"],
            capture_output=True, check=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return {"state": "UNAVAILABLE"}
    return parse_model_archive_observation(result.stdout, time.time())


def probe_collected_host(h: dict, me: str | None, hub: str | None) -> dict:
    """正式 M4 的专用固定探针配置有误时拒绝采集，不走通用 SSH。"""
    if h["id"] in WORKER_WAVE_TARGETS or h["id"] in BACKUP_OBSERVER_TARGETS:
        actual_host = socket.gethostname().split(".", 1)[0]
        if I9_COLLECTOR in (actual_host, me):
            if (actual_host, me, hub) != (I9_COLLECTOR, I9_COLLECTOR, I9_COLLECTOR):
                return {"state": "noaccess", "observation_result": "authority_unverified",
                        "reason": "工作节点专用采集器身份或中枢授权未通过校验"}
            return _probe_worker_wave(h)
    if h["id"] == BOT01_ID:
        actual_host = socket.gethostname().split(".", 1)[0]
        if I9_COLLECTOR in (actual_host, me):
            if (actual_host, me, hub) != (I9_COLLECTOR, I9_COLLECTOR, I9_COLLECTOR):
                return {"state": "noaccess", "observation_result": "authority_unverified",
                        "reason": "工作节点专用采集器身份或中枢授权未通过校验"}
            return probe_official_bot01(h)
    if h["id"] in VPS_OBSERVER_TARGETS:
        actual_host = socket.gethostname().split(".", 1)[0]
        if I9_COLLECTOR in (actual_host, me):
            if (actual_host, me, hub) != (I9_COLLECTOR, I9_COLLECTOR, I9_COLLECTOR):
                return {"state": "noaccess", "observation_result": "authority_unverified",
                        "reason": "VPS 专用采集器身份或中枢授权未通过校验"}
            return probe_official_vps(h)
    if h["id"] == I9_ID:
        actual_host = socket.gethostname().split(".", 1)[0]
        if I9_COLLECTOR in (actual_host, me):
            if (actual_host, me, hub) != (I9_COLLECTOR, I9_COLLECTOR, I9_COLLECTOR):
                return {"state": "noaccess", "observation_result": "authority_unverified",
                        "reason": "i9 专用采集器身份或中枢授权未通过校验"}
            return probe_official_i9(h)
    result = probe_host(h, me, h["zone"] in ("home", "mobile"))
    if h["id"] == "unit-nas-01" and (socket.gethostname().split(".", 1)[0], me, hub) == (
            I9_COLLECTOR, I9_COLLECTOR, I9_COLLECTOR):
        result["model_archive_integrity"] = observe_model_archive_integrity()
    if h["id"] == I9_COLLECTOR and (socket.gethostname().split(".", 1)[0], me, hub) == (
            I9_COLLECTOR, I9_COLLECTOR, I9_COLLECTOR):
        result["tailnet_controlplane_parents"] = observe_m4_controlplane_parents()
    if h["id"] == STUDIO_ID:
        actual_host = socket.gethostname().split(".", 1)[0]
        if (actual_host, me, hub) == (I9_COLLECTOR, I9_COLLECTOR, I9_COLLECTOR):
            result["omlx_readiness"] = probe_studio_service(h)
        elif I9_COLLECTOR in (actual_host, me):
            result["omlx_readiness"] = _studio_observation("unverified")
    if h["id"] == "infra-ops-01" and (socket.gethostname().split(".", 1)[0], me, hub) == (
            I9_COLLECTOR, I9_COLLECTOR, I9_COLLECTOR):
        result["tailnet_device_discovery"] = observe_tailnet_device_discovery()
    if h["id"] == SCHEDULER_ID:
        actual_host = socket.gethostname().split(".", 1)[0]
        if (actual_host, me, hub) == (I9_COLLECTOR, I9_COLLECTOR, I9_COLLECTOR):
            readiness = observe_scheduler(h)
            default = "not_observed" if readiness.get("status") == "observed" else readiness.get("status", "unverified")
            result["omo_health_refresh"] = readiness.pop(
                "omo_health_refresh", {"status": default, "owner": SCHEDULER_ID}
            )
            result["task_hub_readiness"] = readiness
        elif I9_COLLECTOR in (actual_host, me):
            result["task_hub_readiness"] = {"status":"unverified"}
            result["omo_health_refresh"] = {"status": "unverified", "owner": SCHEDULER_ID}
    return result


def probe_official_i9(h: dict) -> dict:
    try:
        profile = load_i9_observer(state_dir() / "i9-observer-profile.json", h)
    except (OSError, ValueError, RecursionError):
        return {"state": "noaccess", "observation_result": "profile_invalid",
                "reason": "i9 专用采集配置缺失或未通过校验", "_respire_sample_at": time.time()}
    result = probe_i9_observer(profile)
    result["_respire_sample_at"] = time.time()
    result["observation_source"] = dict(I9_OBSERVATION_SOURCE)
    return result


def _read_service_marker(path: Path) -> dict:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_nlink != 1 or info.st_mode & 0o077):
            raise ValueError("unsafe service confirmation file")
        raw = handle.read(RESPIRE_MARKER_LIMIT + 1)
    if len(raw) > RESPIRE_MARKER_LIMIT:
        raise ValueError("oversized service confirmation file")
    marker = json.loads(raw)
    if (not isinstance(marker, dict) or set(marker) != {"observed_at", "class", "confirmed"}
            or type(marker["observed_at"]) not in (int, float)
            or not 0 < marker["observed_at"] < math.inf
            or marker["class"] not in ("ready", "bad", "unknown")
            or type(marker["confirmed"]) is not bool
            or (marker["class"] == "unknown" and marker["confirmed"])):
        raise ValueError("invalid service confirmation file")
    return marker


def _write_service_marker(path: Path, marker: dict) -> None:
    # 每轮有独立的 0600 临时文件，持锁原子换入。
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="ascii", dir=path.parent, prefix=".service-readiness-", delete=False
    ) as output:
        stage = Path(output.name)
        try:
            json.dump(marker, output, separators=(",", ":"))
            output.flush()
            os.fsync(output.fileno())
            stage.replace(path)
            sync_directory(path.parent)
        finally:
            stage.unlink(missing_ok=True)


def _send_local_service_warning(host: str, check: str, message: str, now: float) -> None:
    routes = load_toml(CONFIG / "routes.toml")
    channels = routes["severity"]["warn"]["channels"]
    local = notify.LOCAL_SERVICE_CHANNELS
    if not isinstance(channels, list) or tuple(channels) not in (local, local[::-1]):
        raise ValueError("unexpected local service warning route")
    notify.send(host, check, "warn", message, now=now, routes=routes)


def _update_service_alarm(result: dict, directory: Path, *, eligible: bool, now: float | None,
                          host: str, check: str, subject: str, confirmation_field: str,
                          messages: dict, stamp: float | None, value: str | None, verified: bool) -> None:
    """更新正式采样水位。缺样中断计数，旧样本不能前移水位。"""
    if not eligible or type(stamp) not in (int, float) or not 0 < stamp < math.inf:
        return
    kind = "unknown"
    if verified and isinstance(value, str):
        if value == "ready":
            kind = "ready"
        elif value in messages:
            kind = "bad"
    path = directory / f"{subject}-readiness.json"
    try:
        # 确认状态与实际告警使用不同的锁槽。
        with key_lock(directory, f"{host}/{subject}-confirmation"):
            current = time.time() if now is None else now
            if stamp > current:
                return
            prior = _read_service_marker(path)
            previous_stamp = prior.get("observed_at", 0)
            if stamp <= previous_stamp:
                return
            if stamp < current - RESPIRE_MAX_SAMPLE_AGE:
                kind = "unknown"
            confirmed = (kind != "unknown" and kind == prior.get("class")
                         and RESPIRE_MIN_INTERVAL <= stamp - previous_stamp <= RESPIRE_MAX_INTERVAL)
            marker = {"observed_at": stamp, "class": kind, "confirmed": confirmed}
            _write_service_marker(path, marker)
            result[confirmation_field] = marker
            if confirmed and kind == "ready":
                notify.resolve(host, check, now=current)
            elif confirmed and kind == "bad":
                _send_local_service_warning(host, check, messages[value], current)
    except (OSError, ValueError, KeyError, TypeError):
        print(f"警告: {check} 确认状态或本地告警路由不可用，已跳过本次告警操作", file=sys.stderr)


def update_respire_alarm(result: dict, directory: Path, *, eligible: bool, now: float | None = None) -> None:
    stamp = result.pop("_respire_sample_at", None)
    verified = (result.get("state") == "up" and result.get("observation_result") == "success"
                and result.get("observation_source") == I9_OBSERVATION_SOURCE)
    _update_service_alarm(result, directory, eligible=eligible, now=now, host=I9_ID, check=RESPIRE_CHECK,
                          subject="respire", confirmation_field="respire_confirmation",
                          messages=RESPIRE_BAD_MESSAGES, stamp=stamp,
                          value=result.get("respire_ready"), verified=verified)


def update_studio_alarm(result: dict, directory: Path, *, eligible: bool, now: float | None = None,
                        cycle_observed_at: float | None = None) -> None:
    sample = result.get("omlx_readiness")
    if not isinstance(sample, dict):
        sample = {}
    source = sample.get("source")
    verified = (sample.get("status") == "success" and
                source in ({"collector": I9_COLLECTOR, "transport": route, "probe": STUDIO_PROBE}
                           for route in ("tailnet", "office-lan")))
    stamp = sample.get("observed_at")
    _update_service_alarm(result, directory, eligible=eligible, now=now, host=STUDIO_ID, check=STUDIO_CHECK,
                          subject="studio-omlx", confirmation_field="omlx_confirmation",
                          messages=STUDIO_BAD_MESSAGES, stamp=stamp,
                          value=sample.get("readiness"), verified=verified)

    # 缺少可用时间戳时，以正式轮次的时间记录 unknown，中断卷的连续确认。
    if type(stamp) not in (int, float) or not 0 < stamp < math.inf:
        stamp = cycle_observed_at
        verified = False
    volume = sample.get("model_volume")
    value = {"mounted": "ready", "absent": "absent", "wrong_volume": "wrong_volume"}.get(
        volume) if isinstance(volume, str) else None
    _update_service_alarm(result, directory, eligible=eligible, now=now, host=STUDIO_ID,
                          check=STUDIO_MODEL_VOLUME_CHECK, subject=STUDIO_MODEL_VOLUME_CHECK,
                          confirmation_field="model_volume_confirmation", messages=STUDIO_MODEL_VOLUME_MESSAGES,
                          stamp=stamp, value=value, verified=verified)


UNIT_ENDPOINT_CHECKS = {
    **{f"bot-{n:02}-lb-worker": (f"bot-{n:02}", "lb-worker", 8080, "http", "svc:lb-worker-health")
       for n in (1, 2, 3, 4, 6)},
    "bot-05-pbs": ("bot-05", "pbs-api", 8007, "https", "svc:pbs-api-health"),
}
UNIT_ENDPOINT_FAILURES = {
    "TRANSPORT": "单位有线端点连接失败。",
    "TLS": "单位有线端点证书校验失败。",
    "HTTP_STATUS": "单位有线端点返回异常 HTTP 状态。",
    "INVALID_RESPONSE": "单位有线端点健康响应无效。",
    "IDENTITY": "单位有线端点身份与登记不符。",
}
UNIT_ENDPOINT_SAMPLER_SHA = "4f7b07b1b35cdcda077632560f4265151bdeda8b193d79f7309dae389376c25c"


def _read_unit_endpoint_capsule(directory: Path, now: float):
    path = Path.home() / ".local/lib/fleet-ops-readonly/unit_endpoint_health.py"
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError("invalid sampler owner or permissions")
        source = handle.read(16_385)
    if len(source) > 16_384 or hashlib.sha256(source).hexdigest() != UNIT_ENDPOINT_SAMPLER_SHA:
        raise ValueError("unexpected sampler release")
    scope = {"__file__": str(path), "__name__": "fleet_unit_endpoint_reader"}
    exec(compile(source, str(path), "exec"), scope)
    return scope["load_capsule"](directory / "unit-endpoint-health.json", now)


def update_unit_endpoint_alarms(directory: Path, cycle_started_at: float) -> None:
    """Only the M4 full notification cycle can apply unit endpoint samples."""
    now = time.time()
    try:
        sample = _read_unit_endpoint_capsule(directory, now)
        registered, nodes = load_endpoints(), load_inventory()
        if not isinstance(registered, list) or not isinstance(nodes, list):
            raise ValueError("invalid unit endpoint inventory")
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        sample, registered, nodes = None, [], []
    if sample is None or not -60 <= cycle_started_at - sample["sampled_at"] <= 60:
        sample = None
    for endpoint, (host, service, port, protocol, check) in UNIT_ENDPOINT_CHECKS.items():
        matches = [row for row in registered if isinstance(row, dict) and row.get("id") == endpoint]
        valid = len(matches) == 1 and all(matches[0].get(field) == expected for field, expected in (
            ("host", host), ("service", service), ("port", port), ("transport", protocol), ("status", "active"),
        ))
        owners = [row for row in nodes if isinstance(row, dict) and row.get("id") == host]
        if len(owners) == 1:
            role = "backup" if endpoint == "bot-05-pbs" else "worker"
            ip = f"192.168.77.{20 + int(host[-2:])}"
            valid = valid and all(owners[0].get(field) == expected for field, expected in (
                ("role", role), ("zone", "lab"), ("status", "active"), ("lan_ip", ip),
            ))
        else:
            valid = False
        measured = sample["endpoints"][endpoint] if sample is not None and valid else None
        value = (("ready" if measured["state"] == "UP" else measured["reason"])
                 if measured and measured["state"] in {"UP", "DOWN"} else None)
        stamp = sample["sampled_at"] if measured is not None else cycle_started_at
        _update_service_alarm({}, directory, eligible=True, now=now, host=host, check=check,
                              subject=f"{host}-unit-endpoint", confirmation_field="confirmation",
                              messages=UNIT_ENDPOINT_FAILURES, stamp=stamp, value=value,
                              verified=value is not None)


def isolate_fixed_derp_counters(observation: dict) -> None:
    source = observation.get("observation_source")
    if not isinstance(source, dict) or source.get("probe") not in (BOT01_PROBE, BACKUP_OBSERVER_COMMAND, VPS_OBSERVER_COMMAND):
        return
    values = {key: observation.pop(key) for key in sorted(VPS_DERP_FIELDS) if key in observation}
    if values:
        observation["legacy_derp_tcp"] = {"scope": "fixed-addresses", "failure_counts": values}


def reach_alert_what(res: dict) -> str:
    """单机 reach 键的**前缀文案** ⇒ ⇒ 归因必须准确(台账 §0.41 / §0.73)。

    ⚠⚠⚥ 「节点在线但数据面不通」不许喊「不可达」⇒ ⇒ 喊错方向 ⇒ ⇒ 运维会去查电、查机器
      (而机器其实活着, 断的是跨区 DERP 中继那一跳)。
    """
    if _is_relay_unreachable(res):
        return "中继路径不可达(节点在线, 不是宕机)"
    return "不可达" if res.get("state") == "down" else "无法采集(对端有响应)"


def _is_relay_unreachable(res: dict | None) -> bool:
    """这一条是「**节点在线但数据面不通**」⇒ ⇒ 不是宕机, 也不是被拒收。

    ⇒ ⇒ 这是**第三类**故障面(台账 §0.73): `tailscale ping` 有 pong ⇒ ⇒ 机器在 tailnet 里
      活着 ⇒ ⇒ 断的是 SSH 数据面(跨区 DERP 互连那一跳)⇒ ⇒ 运维去查电/查机器都是白跑。
    ⇒ ⇒ 判据是**证据**(pong), 不是名单 ⇒ ⇒ 名单会腐, 证据不会。
    """
    return isinstance(res, dict) and res.get("observation_result") == "relay_unreachable"


def _is_refusal(res: dict) -> bool:
    """这台机器是**被采集器拒收**, 还是**网络/对端失联**?

    ⇒ ⇒ 这是**两类原因**, 混在一起就会喊错方向:
      · 拒收(refusal)= 固定观察者路径的本地配置/身份校验没过(清单口径 / 密钥 / 指纹)
        ⇒ ⇒ **确定性**的本地问题 ⇒ ⇒ 网络再好也不会自愈。
      · 失联(down/timeout)= 网络或对端的问题 ⇒ ⇒ 有可能自愈。
    ⇒ ⇒ 2026-12-10 实测(台账 §0.36): 清单把 7 台 VPS 的 reach 改掉后, 采集器逐台
      **拒收**它们(observation_result=profile_invalid)⇒ ⇒ 而域级键喊的是
      「网段断电/出口故障」⇒ ⇒ **喊错了方向** ⇒ ⇒ 归因必须分开。
    """
    return isinstance(res, dict) and res.get("observation_result") == "profile_invalid"


def zone_covers_host(row: dict | None, res: dict) -> bool:
    """域级键的文案**是否覆盖**本条单机失联的原因 ⇒ ⇒ 决定这条能不能降级为 info。

    ⇒ ⇒ 降级有一个前提: **域级键已经把这个原因说清楚了**。
      · 域级事件全是拒收 ⇒ ⇒ 拒收型单机键被覆盖 ⇒ ⇒ 降级
      · 域级事件全是网络失联 ⇒ ⇒ 网络型单机键被覆盖 ⇒ ⇒ 降级
      · 混合(部分是拒收)⇒ ⇒ 域级键只是**点名**了拒收那部分, 细节仍只在单机键上
        ⇒ ⇒ 拒收型**不降级** ⇒ ⇒ 否则真因(本地配置/契约不符)会被藏进 info
    """
    if not row:
        return False
    refusal = _is_refusal(res)
    event_refusal_only = row.get("refusal_count", 0) == row.get("down")
    return refusal == event_refusal_only


def zone_outages(hosts: list[dict], results: list[dict], thr: dict | None = None) -> dict[str, dict]:
    """群体失联检测(2026-11-05 建立; 2026-12-10 放宽, 台账 §0.31 第一层)。

    旧口径: 同 zone 的 active 机器**全灭**才报 ⇒ ⇒ 「大面积失联但没全灭」这种
    真正的域级事件反而报不出来(2026-12-10 实测: 7 台 VPS 集体 noaccess 时域级键才
    升起, 而那还是半迁移态导致的)。

    新口径: **失联数 ≥ min_down 且 失联率 ≥ min_ratio** 才报。
    ⚠ 为什么是「且」而不是设计稿写的「或」: 「或」会把「3 台真的坏了」也升成域级
      crit ⇒ ⇒ 域级键是 crit 级 ⇒ ⇒ **宁可漏报也不误报** ⇒ ⇒ 「且」正好补上旧口径
      漏掉的那一类: **大面积但没全灭**。
    ⚠ active < 3 台的 zone 无统计意义(旧口径), 保留。
    ⚠ 判据缺失(阈值组没配)⇒ ⇒ 用保守缺省(不报)⇒ ⇒ 绝不因为配置缺失就乱报域级事件。

    返回 {zone: {down, total, ratio, hosts[]}}。ratio 是百分比(0~100)。
    """
    cfg = (thr or {}).get("zone_outage")
    strict = not isinstance(cfg, dict) or not cfg
    min_down, min_ratio = 3, 60.0
    if not strict:
        try:
            min_down = int(cfg.get("min_down", 3))
            min_ratio = float(cfg.get("min_ratio", 60))
        except (TypeError, ValueError):
            strict = True
    out: dict[str, dict] = {}
    by_zone: dict[str, list[tuple[str, dict]]] = {}
    for h, r in zip(hosts, results):
        if h["status"] == "active":
            by_zone.setdefault(h["zone"], []).append((h["id"], r))
    for zone, items in by_zone.items():
        total = len(items)
        if total < 3:
            continue
        lost = [(hid, r) for hid, r in items if r["state"] in ("down", "noaccess")]
        down = len(lost)
        if down == 0:
            continue
        ratio = round(100 * down / total, 1)
        if strict:
            # 阈值组缺失 ⇒ ⇒ 退回**旧口径**(全灭才报)⇒ ⇒ 绝不因为配置缺失就放宽判据
            if down != total:
                continue
        elif down < min_down or ratio < min_ratio:
            continue
        # 归因: 失联里有多少台是**被采集器拒收**(本地配置/契约问题)而不是网络故障
        refused = sorted(hid for hid, r in lost if _is_refusal(r))
        # ⚠⚠⚥ 第三类: **节点在线但数据面不通**(§0.73)⇒ ⇒ 单独点名, 不许混进「网络失联」
        relay = sorted(hid for hid, r in lost if _is_relay_unreachable(r))
        out[zone] = {"down": down, "total": total, "ratio": ratio,
                     "hosts": sorted(hid for hid, _ in lost),
                     "refused": refused, "refusal_count": len(refused),
                     "relay_blocked": relay, "relay_blocked_count": len(relay)}
    return out


def zone_outage_message(zone: str, row: dict) -> str:
    """域级键的文案: **归因必须准确** —— 采集器拒收 ≠ 网络故障。

    ⚠ 2026-12-10 实测(台账 §0.36/§0.41): 7 台 VPS 被采集器**拒收**(清单口径不符)时,
      域级键喊的是「网段断电/出口故障」⇒ ⇒ 喊错方向 ⇒ ⇒ 值班的人会去查电和网络,
      而真因是清单那一个字段 ⇒ ⇒ 现在按失联原因归因:
      · 全部是**拒收** ⇒ ⇒ 「被采集器拒收(本地配置/契约问题), 不是网络故障」
      · 部分拒收 ⇒ ⇒ 两种原因都点名
      · 没有拒收 ⇒ ⇒ 才是「网段断电/出口故障?」
    ⚠⚠⚥ **第三类**(台账 §0.73): 「**节点在线但数据面不通**」⇒ ⇒ 单独点名
      ⇒ ⇒ 否则运维会照着「失联」去查电、查机器, 而机器其实活着(§0.69 实测: aly / bj-aly
      的 `tailscale ping` 都有 pong, 断的是跨区 DERP 互连那一跳)。
    """
    refused = row.get("refused") or []
    n_ref = row.get("refusal_count", len(refused))
    relay = row.get("relay_blocked") or []
    n_relay = row.get("relay_blocked_count", len(relay))
    hosts = row.get("hosts") or []
    names = ", ".join(hosts[:8])
    more = " …" if len(hosts) > 8 else ""
    relay_note = ""
    if n_relay:
        relay_note = (f"; 其中 {n_relay} 台**节点在线但 SSH 数据面不通**"
                      f"(跨区 DERP 中继路径, 不是宕机): {', '.join(relay[:8])}")
    if n_ref and n_ref == row.get("down"):
        return (f"{zone} 区 {row['down']}/{row['total']} 台 active 机器**被采集器拒收**"
                f"(本地配置/契约不符, 不是网络故障): {names}{more}")
    if n_relay and n_relay == row.get("down"):
        return (f"{zone} 区 {row['down']}/{row['total']} 台 active 机器**SSH 数据面不通**"
                f"(节点在线, 跨区 DERP 中继路径, 不是宕机): {names}{more}")
    if n_ref:
        return (f"{zone} 区 {row['down']}/{row['total']} 台 active 机器失联"
                f"({row.get('ratio', 0):.0f}%), 其中 {n_ref} 台**被采集器拒收**"
                f"(本地配置/契约问题), 其余 {row['down'] - n_ref} 台为网络/对端失联: "
                f"{names}{more}{relay_note}")
    if row.get("down") == row.get("total"):
        return (f"{zone} 区 {row['down']}/{row['total']} 台 active 机器全员失联"
                f"(网段断电/出口故障?){relay_note}")
    return (f"{zone} 区 {row['down']}/{row['total']} 台 active 机器失联"
            f"({row.get('ratio', 0):.0f}%): {names}{more}{relay_note}")


def main() -> int:
    global _LAN_TRACE, _PROBE_TRACE
    cycle_started_at = time.time()
    _LAN_TRACE = True
    _PROBE_TRACE = True
    log = state_dir() / "lan-prime.log"
    try:
        if not log.is_symlink():
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text("proxy=lab_connect\n")
    except OSError:
        pass
    ensure_lab_connect()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--notify", action="store_true")
    ap.add_argument("--only", action="append", default=[])
    a = ap.parse_args()

    hosts = [h for h in load_inventory() if (not a.only or h["id"] in a.only)]
    thr = load_toml(CONFIG / "thresholds.toml")
    me = local_host_id()
    hub = None
    if me == I9_COLLECTOR:
        try:
            hub = (local_config_dir() / "hub").read_text().strip()
        except (OSError, UnicodeError):
            pass
    probed = [h for h in hosts if h["status"] in ("active", "optional")]

    # ★ 从 probed 里被排除的主机，其历史 reach 告警必须主动 resolve。
    # 否则它会永远 firing —— 因为检查根本不会再去碰它。
    # 实测（2026-12-13）：embp2014 改成 status=retired 后不在 probed 里，
    # 但它此前的 reach 告警仍 firing，而代码里那段 retired 跳过逻辑**根本执行不到**。
    if a.notify:
        for h in hosts:
            if h.get("status") not in ("active", "optional") and h.get("id"):
                try:
                    notify.resolve(h["id"], "reach")
                except Exception as exc:  # noqa: BLE001
                    # resolve 失败本身不该阻断采集，但**必须留痕**：
                    # 静默成功会掩盖"告警一直挂着没人清"（本轮踩过同类坑）
                    print(f"  [warn] resolve {h['id']}/reach 失败: "
                          f"{type(exc).__name__}", file=sys.stderr)

    def _probe(h):
        return probe_collected_host(h, me, hub)

    def _run_batch(group, workers, into):
        if not group:
            return
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for host, result in zip(group, pool.map(_probe, group)):
                into[host["id"]] = result

    # 跳板先于两台 VM，两台 VM 先于 8 路并发。VM 的 ProxyJump 打在 exec-host 上。
    hyper = [h for h in probed if h["id"] == "exec-host-01"]
    guests = [h for h in probed if h["id"] in ("vm-code-01", "vm-browser-01")]
    rest = [h for h in probed if h["id"] not in ("exec-host-01", "vm-code-01", "vm-browser-01")]
    by_id = {}
    _run_batch(hyper, 1, by_id)
    _run_batch(guests, 2, by_id)
    _run_batch(rest, 8, by_id)
    results = [by_id[h["id"]] for h in probed]

    try:
        prev_state = json.loads((state_dir() / "state.json").read_text())
    except (OSError, ValueError):
        prev_state = {}
    prev_hosts, prev_ts = prev_state.get("hosts", {}), prev_state.get("ts") or 0

    # 采集 Tailnet peer 信息(用于拓扑连线)
    tailnet_peers = {}
    try:
        # ⚠ 2026-12-22 §0.91 同类: 裸 "tailscale" 依赖 cron 的 PATH(通常只 /usr/bin:/bin),
        #   Mac 上 tailscale 在 /opt/homebrew/bin ⇒ FileNotFoundError 被下面 except 静默吞,
        #   每轮 tailnet_peers 恒空 ⇒ HawkUI-Fleet 拓扑连线拿不到 Peer(实测 state.json 0 peers)。
        #   且必须带上 --socket: 中枢 tailscaled 跑在 brew sock, 裸 `tailscale status` 走默认
        #   socket 会挂到超时。统一用 tailscale_command() 同时解析 bin + socket。
        try:
            from tailscale_runtime import tailscale_command  # type: ignore[import-not-found]
        except ModuleNotFoundError:
            from tools.tailscale_runtime import tailscale_command  # type: ignore[import-not-found]
        ts_output = subprocess.run(tailscale_command("status", "--json"),
                                   capture_output=True, text=True, timeout=8).stdout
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
        isolate_fixed_derp_counters(res)
        # 连续失败计数:偶发超时不该立刻报警
        failing = res["state"] in ("down", "noaccess")
        res["fails"] = prev_hosts.get(h["id"], {}).get("fails", 0) + 1 if failing else 0
        # 探针只跑了一半(超时但已出指标)的连续轮次: **不进告警词表**(那是"部分覆盖", 不是故障),
        #   但必须能被看见 —— 否则"每轮都只收一半指标"会静默很久, 要等别的症状才被发现。
        res["partial_streak"] = (prev_hosts.get(h["id"], {}).get("partial_streak", 0) + 1
                                 if res.get("probe_partial") else 0)
        if res["state"] == "up":
            # 网络速率差分: 计数器差 / 时间差;dt>=60 防 --only 调试产生天文速率,
            # uptime 回退 = 对端重启 = 计数器清零,跳过本轮
            p = prev_hosts.get(h["id"], {})
            dt = state["ts"] - prev_ts
            # 首个精确计数样本不能与通用探针的浮点计数作差。
            comparable_counters = (res.get("observer_net_counters_state") != "verified"
                                   or p.get("observer_net_counters_state") == "verified")
            if (dt >= 60 and "net_rx_bytes" in res and "net_rx_bytes" in p
                    and comparable_counters
                    and res.get("uptime_s", 0) >= p.get("uptime_s", 0)):
                res["net_rx_kbps"] = round(max(0, res["net_rx_bytes"] - p["net_rx_bytes"]) * 8 / dt / 1000)
                res["net_tx_kbps"] = round(max(0, res["net_tx_bytes"] - p["net_tx_bytes"]) * 8 / dt / 1000)
            res["breaches"] = {k: v[0] if v else None for k, v in breaches(res, thr, h['role'], h['id']).items()}
        state["hosts"][h["id"]] = res

    # ── 告警下发(2026-12-10: 从采集循环里挪出来, 因为域级判定需要**全量**结果) ──
    # 为什么挪: 域级键与单机键要**互斥**(台账 §0.31 第二层)⇒ ⇒ 必须先算完整域的
    # 失联情况, 才知道哪些单机 reach 键该降级 ⇒ ⇒ 逐台发通知的老结构做不到。
    if a.notify:
        outages = zone_outages(probed, results, thr)
        # 域级键先发: 单机键的降级文案要引用它
        for zone in sorted({h["zone"] for h in probed}):
            row = outages.get(zone)
            if row:
                # host 用 zone 名(不在清单 → tier_of 返回 None → 不降级, crit 直达 push 通道)
                notify.send(f"{zone}-zone", "outage", "crit", zone_outage_message(zone, row))
            else:
                notify.resolve(f"{zone}-zone", "outage")
        for h, res in zip(probed, results):
            row = outages.get(res["zone"])
            zone_out = row is not None
            # ★ off-tailnet 节点不该产生 reach 告警（2026-12-13 实测）：
            # bwg2 在 inventory 里 status=optional、tailnet_ip=None ⇒ 它根本不在
            # tailnet 上，永远采不到。但 reach 检查仍无限重试 ⇒ 该告警 firing
            # **290 小时 / count=2730**，属于"永不 resolve"的噪声。
            # 判定：既无 tailnet_ip 也无 tailnet_name ⇒ 不是 tailnet 节点 ⇒ 跳过，
            # 并把历史 reach 告警 resolve 掉（否则它会永远 firing）。
            if not h.get("tailnet_ip") and not h.get("tailnet_name"):
                notify.resolve(h["id"], "reach")
                continue
            # retired 主机同理：创造者已裁决不再纳入运维（embp2014），
            # 它的 reach 告警不该持续 firing。
            if h.get("status") == "retired":
                notify.resolve(h["id"], "reach")
                continue
            if res["state"] in ("down", "noaccess"):
                if threshold_crossed(res["fails"], THRESHOLD_OP, thr["reach"]["confirm"]):
                    sev = reach_severity(h, res["state"], thr)
                    what = reach_alert_what(res)
                    msg = f"{what}(连续 {res['fails']} 次): {res['reason']}"
                    if zone_out:
                        # ★ 第二层: 域级已触发 ⇒ ⇒ 单机键**降级为 info**, 不删不改键。
                        #   为什么不抑制: 抑制要额外持久化抑制态, 域级恢复时还得重新评估
                        #   (设计稿 §三 第二层的要求)⇒ ⇒ 而**降级是无状态的** ⇒ ⇒
                        #   域级恢复后的下一轮, 本键自动升回原严重度(notify 的升级判定
                        #   会重新投递)⇒ ⇒ 不会留永久空洞, 也不会漏掉恢复。
                        #   info 不进 SwiftBar 告警位、不推手机(config/routes.toml)
                        #   ⇒ ⇒ 告警面降噪, 观察不减(state.json 仍逐台记录)。
                        #
                        # ⚠ 2026-12-10 复盘纠偏(台账 §0.41): 降级有一个前提 —— **域级键的
                        #   文案确实覆盖了本条的原因**。域级键按「拒收 vs 网络」归因 ⇒ ⇒
                        #   纯网络事件里被拒收的那几台(混合场景)不能跟着降级 ⇒ ⇒ 否则
                        #   真因(本地配置/契约不符)会被藏进 info ⇒ ⇒ 归因不同就不降级。
                        refusal = _is_refusal(res)
                        if zone_covers_host(row, res):
                            sev = "info"
                            cause = "被采集器拒收" if refusal else "失联"
                            msg += (f" ⇒ ⇒ {res['zone']} 区已升起域级键({res['zone']}-zone/outage), "
                                    f"本条({cause})降级为 info")
                        else:
                            msg += (f" ⇒ ⇒ {res['zone']} 区已升起域级键({res['zone']}-zone/outage), "
                                    f"但本条原因与域级键的归因不同 ⇒ ⇒ **不降级**, 保留原严重度")
                    notify.send(h["id"], "reach", sev, msg)
            elif res["state"] == "up":
                notify.resolve(h["id"], "reach")
                for check, br in breaches(res, thr, h['role'], h['id']).items():
                    if br:
                        notify.send(h["id"], check, br[0], br[1])
                    else:
                        notify.resolve(h["id"], check)
            elif res["state"] == "skipped":
                # 按契约不采集 ⇒ 可达性不再是断言对象, 旧告警必须解除。
                # (2026-12-03: nas、mbp-5-rex 因清单未声明 SSH 入口而 skipped,
                #  旧实现漏掉这一支, 两台的 reach 告警永久 firing。)
                notify.resolve(h["id"], "reach")

    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    i9 = state["hosts"].get(I9_ID)
    official = (a.notify and not a.only and me == hub == I9_COLLECTOR
                and socket.gethostname().split(".", 1)[0] == I9_COLLECTOR)
    if i9 is not None:
        update_respire_alarm(i9, d, eligible=official)
    elif official:
        # 本轮清单没有待采的 i9。按这轮原时间中断确认，不补造主机行。
        update_respire_alarm({"_respire_sample_at": state["ts"]}, d, eligible=True)
    studio = state["hosts"].get(STUDIO_ID)
    if studio is not None:
        update_studio_alarm(studio, d, eligible=official, cycle_observed_at=state["ts"])
    elif official:
        update_studio_alarm({"omlx_readiness": _studio_observation("unverified", observed_at=state["ts"])},
                            d, eligible=True)
    if official:
        update_unit_endpoint_alarms(d, cycle_started_at)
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
                isolate_fixed_derp_counters(state["hosts"][hid])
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
    # ⚠⚠⚥ 第三类单列(§0.73): 节点在线但数据面不通 ⇒ ⇒ 别混进「down 台数」里误导运维
    relay = [h["id"] for h, r in zip(probed, results) if _is_relay_unreachable(r)]
    skipped = sum(r["state"] == "skipped" for r in results)
    _relay_note = f" (其中 {len(relay)} 台节点在线/数据面不通: {', '.join(relay)})" if relay else ""
    print(f"采集完成: up={up} down={down or 0} skipped={skipped}{_relay_note}  -> {d / 'state.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
