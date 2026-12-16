#!/usr/bin/env python3
# <xbar.title>Fleet Ops</xbar.title>
# <xbar.desc>多机运维抓手:告警、机器状态、IPv6 暴露、一键操作。只读 fleet-ops 写出的状态文件。</xbar.desc>
# <swiftbar.hideAbout>true</swiftbar.hideAbout>
# <swiftbar.hideRunInTerminal>true</swiftbar.hideRunInTerminal>
# <swiftbar.hideLastUpdated>false</swiftbar.hideLastUpdated>
"""SwiftBar 插件。只用标准库(兼容 macOS 自带 Python 3.9),只读状态文件,绝不在这里做采集。

安装:  ln -s ~/Project/fleet-ops/swiftbar/fleet.1m.py ~/.config/swiftbar-plugins/fleet.1m.py
"""
from __future__ import annotations

import json
import math
import os
import re
import select
import shlex
import shutil
import signal
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Iterable
from contextlib import closing
from datetime import datetime
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from urllib.request import urlopen

REPO = Path(os.path.realpath(__file__)).parent.parent  # 经软链也能找到仓库
sys.path.insert(0, str(REPO))
from hawkui.observation import STALE_AFTER_S, is_stale, project_host, state_age

STATE = Path(os.environ.get("FLEET_OPS_STATE", Path.home() / ".local/state/fleet-ops"))
# 过期阈值已在 hawkui.observation.STALE_AFTER_S 统一(HawkUI/SwiftBar 共享, 与采集周期对齐)

CONF = Path(os.environ.get("FLEET_OPS_CONFIG", Path.home() / ".config/fleet-ops"))


def _read(name: str) -> str:
    try:
        return (CONF / name).read_text().strip()
    except OSError:
        return ""


ME = os.environ.get("FLEET_OPS_HOST") or _read("host")
HUB = _read("hub")  # hub 的 ssh 别名;本机不是 hub 时,动作都转到 hub 上执行

ZONE_ORDER = ("home", "mobile", "lab", "cloud")
ZONE_TITLE = {"home": "家庭", "mobile": "移动", "lab": "实验网", "cloud": "公网 VPS"}

CENTERS = (
    ("infra-ops-01", "运维中枢"),
    ("infra-net-01", "网络中枢"),
    ("exec-host-01", "数据中枢 · UM870"),
)
HEALTH_RESPONSE_LIMIT = 64 * 1024

# ---- 远程摘要(remote-summary 模式)契约 --------------------------------------
# 这个模式是显式开启的:配置目录里的 swiftbar-mode 内容必须精确等于 remote-summary。
REMOTE_SUMMARY_MODE = "remote-summary"
REMOTE_SUMMARY_TIMEOUT_S = 38        # 摘要命令最长等待(秒)
REMOTE_SUMMARY_MAX_BYTES = 8192      # 摘要载荷上限;超了立刻拒收(不等 EOF)
REMOTE_SUMMARY_CHUNK_BYTES = 8192    # 读块大小(与 hawkui/service_health 同口径)
REMOTE_SUMMARY_MAX_AGE_S = 120       # 摘要观测时刻的最长时间窗(秒)
REMOTE_SUMMARY_VERDICTS = ("PASS", "PENDING", "BLOCKED", "INVALID")
# 允许的访问路径:只有这几条是「已知通路」,其余(含 b-office-lan-https)一律拒收
REMOTE_SUMMARY_PATHS = ("a-https", "a-ssh", "b-https", "m4-ssh")
# 只有这几条通路带「采样合同」(采样台数 / 活跃告警 / 观测时刻);m4 只有四字段合同
REMOTE_SUMMARY_SAMPLING_PATHS = ("a-https", "a-ssh", "b-https")
_HOST_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
REMOTE_SUMMARY_SOURCE_RE = re.compile(_HOST_LABEL + r"(?:\." + _HOST_LABEL + r")*")
# 与 tools/discovery_summary.py 同口径的 UTC 时间戳格式(认 Z,py3.9 不认)
UTC_TIMESTAMP_RE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:\+00:00|Z)")

# 旧 state 无 _metrics 投影时的内置兜底(与 config/metrics.toml 保持一致)
DEFAULT_METRICS = {
    "cpu_used_pct": {"render": "C{b}{v:.0f}%", "order": 10},
    "temp_c": {"render": "{v}°", "order": 15},
    "disk_used_pct": {"render": "盘{b}{v:.0f}%", "order": 20},
    "mem_used_pct": {"render": "存{b}{v:.0f}%", "order": 30},
    "load_per_core": {"render": "载{v:.1f}", "order": 40},
    "sshbrute_today": {"render": "🧨{v}", "order": 5},
}


def load(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def uv() -> str:
    return shutil.which("uv") or next((p for p in ("/opt/homebrew/bin/uv", str(Path.home() / ".local/bin/uv"))
                                       if os.path.exists(p)), "uv")


def action(label: str, tool: str, *args: str, indent: str = "") -> str:
    """一个可点击的菜单项,后台跑 tools/<tool> args,完成后刷新菜单。

    本机就是 hub(或没配 hub)时直接本地执行;否则经 ssh 在 hub 上执行——
    状态是从 hub 同步来的,在本机改会被下一次同步覆盖。
    """
    if HUB and ME != HUB:
        remote = "cd ~/Project/fleet-ops && PATH=$HOME/.local/bin:/opt/homebrew/bin:$PATH " + " ".join(
            shlex.quote(x) for x in ("uv", "run", "--script", f"tools/{tool}", *args))
        argv = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=8", HUB, remote]
        exe = "/usr/bin/ssh"
    else:
        argv = ["run", "--script", str(REPO / "tools" / tool), *args]
        exe = uv()
    params = " ".join(f"param{i}={shlex.quote(a)}" if " " in a else f"param{i}={a}"
                      for i, a in enumerate(argv, 1))
    return f"{indent}{label} | bash={exe} {params} terminal=false refresh=true"


def fmt_rate(kbps: float) -> str:
    """kbps → 人话: <1000 用 Kbps, ≥1000 用 Mb/s。"""
    return f"{kbps:.0f}K" if kbps < 1000 else f"{kbps/1000:.1f}M"


BAR = "▁▂▃▄▅▆▇█"  # 八档微型条(btop/Grafana bar-gauge 思路: 比例感优于纯数字)


def bar8(v: float, vmax: float = 100.0) -> str:
    """值 → 单字符八档条(越界截断)。"""
    try:
        return BAR[max(0, min(7, int(float(v) / vmax * 8)))]
    except (ValueError, TypeError, ZeroDivisionError):
        return "·"


def host_summary(hosts: Iterable[dict]) -> tuple[int, str]:
    """展示采集器状态。无法连接和无权限都计入探测失败。

    ⚠⚠⚥ 台账 §0.73: 「**节点在线但数据面不通**」那一类**单列** ⇒ ⇒ 不许混进「探测失败」
      ⇒ ⇒ 混进去就等于喊「机器挂了」⇒ ⇒ 运维会去查电、查机器(而机器其实活着)。
      判据是 `observation_result`(证据), 不是人工名单(名单会腐)。
    """
    rows = list(hosts)
    counts = Counter()
    relay = 0
    for host in rows:
        state = host.get("state")
        counts[state if isinstance(state, str) else "unknown"] += 1
        if host.get("observation_result") == "relay_unreachable":
            relay += 1
    total = sum(counts.values())
    online = counts["up"]
    failed = counts["down"] + counts["noaccess"] - relay
    skipped = counts["skipped"]
    unknown = total - online - failed - skipped - relay
    parts = [f"在线 {online}/{total}", f"探测失败 {failed}", f"跳过 {skipped}"]
    if relay:
        parts.append(f"路径不可达(节点在线) {relay}")
    if unknown:
        parts.append(f"未知 {unknown}")
    return online, " · ".join(parts)


def zone_head(zone_rows: list) -> str:
    """分区标题使用与总览相同的状态，并显示在线机器的平均 CPU。"""
    _, summary = host_summary(h for _, h in zone_rows)
    cpus = [h["cpu_used_pct"] for _, h in zone_rows
            if h.get("state") == "up" and "cpu_used_pct" in h]
    parts = [summary]
    if cpus:
        parts.append(f"cpu均值{sum(cpus)/len(cpus):.0f}%")
    return " · ".join(parts)


def cpu_sparkline(hid: str, points: int = 20) -> str:
    """从 history.jsonl 尾部读该机最近 N 个 CPU 采样,画 ▁▂▃▄▅▆▇█ 迷你趋势。

    尾读 64KB 容忍轮转半行(逐行 try);无数据返回空串(调用方不渲染)。
    """
    path = STATE / "history.jsonl"
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 65536))
            tail = f.read().decode("utf-8", errors="ignore")
    except OSError:
        return ""
    vals = []
    for line in tail.splitlines():
        try:
            row = json.loads(line)
            v = row.get(hid, {}).get("cpu_used_pct")
            if v is not None:
                vals.append(float(v))
        except (ValueError, AttributeError):
            continue
    if len(vals) < 3:
        return ""
    vals = vals[-points:]
    blocks = "▁▂▃▄▅▆▇█"
    return "".join(blocks[min(7, int(v / 100 * 8))] for v in vals)


def fmt_age(sec: float) -> str:
    sec = int(sec)
    if sec < 90:
        return f"{sec}s"
    if sec < 5400:
        return f"{sec // 60}m"
    return f"{sec // 3600}h"


def hawkui_custom_alerts() -> list:
    """本机 HawkUI 面板的自定义阈值告警(:3000 现算不落盘 → 拉一次 API)。
    HawkUI 不在/超时 → 空列表静默(菜单栏不依赖面板存活)。"""
    try:
        with urlopen("http://127.0.0.1:3000/api/overview", timeout=1) as r:
            return json.loads(r.read()).get("custom_alerts") or []
    except Exception:
        return []


def hawkui_service_health() -> dict:
    """从本机 HawkUI 读取已投影的服务数据。"""
    try:
        with closing(HTTPConnection("127.0.0.1", 3000, timeout=1)) as connection:
            connection.request("GET", "/api/service-health")
            with connection.getresponse() as response:
                if response.status != 200:
                    return {}
                data = response.read(HEALTH_RESPONSE_LIMIT + 1)
        if len(data) <= HEALTH_RESPONSE_LIMIT:
            reading = json.loads(data)
            if isinstance(reading, dict):
                return reading
    except (OSError, HTTPException, ValueError, RecursionError):
        pass
    return {}


def field(record, key):
    return record.get(key) if isinstance(record, dict) else None


def center_service_status(section, verdict, labels, *, fresh_states=("FRESH",)):
    state = field(section, "state")
    if state == "STALE":
        return "数据已过期"
    age = field(section, "age_seconds")
    label = labels.get(verdict) if isinstance(verdict, str) else None
    if state not in fresh_states or label is None or type(age) is not int or not 0 <= age <= STALE_AFTER_S:
        return "数据不可用"
    return f"{label}（{fmt_age(age)}前）"


def endpoint_verdict(endpoint, *required_checks):
    checks = field(endpoint, "checks")
    results = [field(checks, name) for name in required_checks]
    if not all(isinstance(result, str) and result for result in results):
        return None
    status = field(endpoint, "status")
    if status == "PASS" and any(result != "PASS" for result in results):
        return None
    return status


def center_services(hid: str, health: dict) -> str:
    if hid == "infra-ops-01":
        shadow = field(health, "shadow_coverage")
        row = field(field(shadow, "hosts"), hid)
        status = center_service_status(shadow, field(row, "pair_state"), {
            "PAIRED": "已配对", "UNPAIRED": "未配对",
        }, fresh_states=("FRESH", "DEGRADED"))
        return f"采集比对 {status}"
    if hid == "infra-net-01":
        endpoints = field(health, "endpoints")
        labels = {"PASS": "正常", "DEGRADED": "异常"}
        dns = field(endpoints, "infra-net-01-coredns")
        https = field(endpoints, "infra-net-01-ops-https")
        dns_status = center_service_status(health, endpoint_verdict(dns, "udp", "tcp"), labels)
        https_status = center_service_status(health, endpoint_verdict(https, "https"), labels)
        summary = [f"DNS {dns_status}", f"HTTPS {https_status}"]
        if field(health, "state") == "FRESH":
            readiness = field(field(https, "gateway_checks"), "readiness")
            if isinstance(readiness, str) and readiness:
                verdict = "PASS" if readiness == "PASS" else "DEGRADED"
                status = center_service_status(health, verdict, labels)
                summary.append(f"就绪检查 {status}")
            if field(health, "summary_available") is False:
                summary.append("总览摘要不可用")
        return " · ".join(summary)
    unit = field(health, "unit_service_health")
    row = field(field(unit, "hosts"), hid)
    status = center_service_status(unit, field(row, "state"), {
        "UP": "可达", "HTTP_ERROR": "响应异常", "UNREACHABLE": "不可达",
    })
    return f"PVE 管理 {status}"


def ssh_menu(hid: str) -> str:
    return (f"--⌨️ ssh 连接 | bash=/usr/bin/python3 param1={REPO}/tools/open_ssh.py "
            f"param2={hid} terminal=false refresh=false")


def _safe_token(v: object) -> str:
    if not isinstance(v, str):
        return ""
    s = v.strip()
    return s if s and re.fullmatch(r"[A-Za-z0-9._:-]+", s) else ""


def address_line(meta: dict) -> str:
    """从 generated/nodes.json 投影渲染安全地址行(过滤控制符与 | 注入)。"""
    ts_ip = _safe_token(meta.get("tailnet_ip"))
    lan_ip = _safe_token(meta.get("lan_ip"))
    parts = []
    if ts_ip:
        parts.append(f"TS {ts_ip}")
    if lan_ip:
        parts.append(f"LAN {lan_ip}")
    if not parts:
        return ""
    return f"--🌐 {' · '.join(parts)} | size=11 color=gray"


def identify_menu(hid: str, meta: dict, st: str) -> str:
    """在役单位物理机在线时提供一键声光/语音寻机入口(自动排除 VM/NAS/离线机)。"""
    if st != "up" or meta.get("zone") != "lab" or meta.get("status") != "active":
        return ""
    if meta.get("role") == "nas":
        return ""
    host_os = meta.get("os")
    if host_os not in ("macos", "linux"):
        return ""
    access = str(meta.get("access_name") or "")
    if hid.startswith("vm-") or access.startswith("unit-vm-"):
        return ""
    target = _safe_token(access) or _safe_token(hid)
    if not target:
        return ""
    label = f"🔊 语音寻机 ({target})" if host_os == "macos" else f"📍 声光寻机 ({target})"
    return (f"--{label} | bash={uv()} param1=run param2=--script "
            f"param3={REPO}/tools/identify_node.py param4={target} terminal=false refresh=false")


def print_centers(hosts: dict, state: dict, now: float, stale: bool) -> None:
    centers = [(hid, name) for hid, name in CENTERS if hid in hosts]
    if not centers:
        return
    health = hawkui_service_health()
    print("三中枢 | size=11 color=gray")
    for hid, name in centers:
        sample = project_host(hid, hosts[hid], state, now)
        age = sample["observation_age_s"]
        if age is None:
            summary = "样本时间未知"
        elif stale or age > STALE_AFTER_S:
            summary = f"样本已过期（{fmt_age(age)}前）"
        else:
            status = {
                "up": "主机在线", "warn": "主机指标告警", "crit": "主机指标严重告警",
                "down": "主机不可达", "noaccess": "主机无法采集",
                "timeout": "主机采集超时", "skipped": "主机已跳过",
            }.get(sample["status"], "主机状态未知")
            carried = "（沿用）" if sample["carried_forward"] else ""
            summary = f"{status} · 样本 {fmt_age(age)}前{carried}"
        print(f"{name} · {summary} · {center_services(hid, health)} | size=11")
        print(ssh_menu(hid))
    print("🦅 打开 HawkUI | href=http://127.0.0.1:3000")
    print("---")


def wol_table() -> dict[str, str]:
    """hosts.toml 的 id→wol_mac 粗解析(py3.9 无 tomllib; 与 tools/wol.py 同口径)。"""
    out: dict[str, str] = {}
    cur = None
    try:
        for line in (REPO / "inventory" / "hosts.toml").read_text().splitlines():
            s = line.strip()
            if s.startswith('id = "'):
                cur = s.split('"')[1]
            elif cur and s.startswith('wol_mac = "'):
                out[cur] = s.split('"')[1]
    except OSError:
        pass
    return out


def node_type_names(meta: dict, taxonomy: object) -> list[str]:
    node_types = meta.get("node_types")
    if not isinstance(node_types, list) or not isinstance(taxonomy, dict):
        return []

    labels = []
    for node_type in node_types:
        if not isinstance(node_type, str):
            continue
        label = taxonomy.get(node_type)
        # 管道和控制字符会被 SwiftBar 解析成菜单属性或新行。
        if (isinstance(label, str) and label.isprintable() and label.strip()
                and "|" not in label and label not in labels):
            labels.append(label)
    return labels


def _finite_number(value) -> bool:
    """是不是有限数字(bool 不算数字:Python 里 bool 是 int 的子类)。"""
    if type(value) is int:
        return True
    return type(value) is float and math.isfinite(value)


def _parse_utc_timestamp(value):
    """ISO-8601 UTC 时间戳 → epoch 秒;格式不对返回 None(读不到 ≠ 0)。"""
    if not isinstance(value, str) or not UTC_TIMESTAMP_RE.fullmatch(value):
        return None
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except ValueError:
        return None
    return parsed.timestamp()


def _reap_remote_summary(process) -> None:
    """回收摘要子进程:杀进程组 + 收管道 + wait,不留僵尸、不占着 SwiftBar 刷新。

    ⚠ 只在还没 wait 过时杀:wait 之后 pid 可能被系统复用,乱 killpg 会伤到无关进程组。
    """
    if process.returncode is None:
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        except OSError:
            pass
    try:
        if process.stdout is not None:
            process.stdout.close()
    except OSError:
        pass
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def capture_remote_summary(command, timeout: float) -> bytes:
    """跑远端摘要命令并取回标准输出(有上限)。

    契约:
    - 超时 ⇒ 抛 subprocess.TimeoutExpired,并回收子进程与管道;
    - 输出超上限 ⇒ 立刻停(不等 EOF),抛 ValueError;
    - 非零退出码 ⇒ 连同输出一起拒收,抛 ValueError(输出不外泄)。

    读法与 hawkui/service_health.py 的 fetch_ssh_json 同口径:8192 一块,总量超上限即拒。
    """
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        fd = process.stdout.fileno()
        deadline = time.monotonic() + timeout
        chunks = []
        total = 0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(command, timeout)
            ready, _, _ = select.select([fd], [], [], remaining)
            if not ready:
                raise subprocess.TimeoutExpired(command, timeout)
            chunk = os.read(fd, REMOTE_SUMMARY_CHUNK_BYTES)
            if not chunk:
                break
            total += len(chunk)
            if total > REMOTE_SUMMARY_MAX_BYTES:
                # ⚠ 超限就停:继续读只会拖到 EOF,远端可以无限灌
                raise ValueError("remote summary payload exceeds limit")
            chunks.append(chunk)
        if process.wait(timeout=max(0.0, deadline - time.monotonic())) != 0:
            # 非零退出码的输出一律连同内容一起拒收,不许半信半疑地渲染
            raise ValueError("remote summary command failed")
        return b"".join(chunks)
    finally:
        _reap_remote_summary(process)


def parse_remote_summary(payload, now: float) -> dict:
    """校验远端摘要载荷;不合契约一律抛 ValueError(调用方只报「不可用」,不外泄原文)。

    契约:
    - 载荷是 UTF-8 的 JSON 对象,且不超过 REMOTE_SUMMARY_MAX_BYTES;
    - source 是合法主机名,access_path 在已知通路集合里;
    - inventory_hosts 是正整数,且等于维护分类台数之和(远端自己的清单要自洽);
    - 采样通路(a-*/b-*)还要 sampled_hosts / active_alerts / observed_at 三件套:
      采样台数不得大于清单台数,观测时刻必须有限且落在时间窗内。
    """
    if not isinstance(payload, (bytes, bytearray)):
        raise ValueError("remote summary payload must be bytes")
    if len(payload) > REMOTE_SUMMARY_MAX_BYTES:
        raise ValueError("remote summary payload too large")
    try:
        text = bytes(payload).decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("remote summary payload is not utf-8")
    try:
        report = json.loads(text)
    except ValueError:
        raise ValueError("remote summary payload is not json")
    if not isinstance(report, dict):
        raise ValueError("remote summary payload is not an object")

    source = report.get("source")
    if not isinstance(source, str) or not REMOTE_SUMMARY_SOURCE_RE.fullmatch(source):
        raise ValueError("remote summary source is not a hostname")
    access_path = report.get("access_path")
    if access_path not in REMOTE_SUMMARY_PATHS:
        raise ValueError("remote summary access path is unknown")

    inventory_hosts = report.get("inventory_hosts")
    if type(inventory_hosts) is not int or inventory_hosts <= 0:
        raise ValueError("remote summary inventory size is invalid")
    maintenance = report.get("maintenance")
    if not isinstance(maintenance, dict) or set(maintenance) != set(REMOTE_SUMMARY_VERDICTS):
        raise ValueError("remote summary maintenance is invalid")
    counts = {}
    for verdict in REMOTE_SUMMARY_VERDICTS:
        value = maintenance[verdict]
        if type(value) is not int or value < 0:
            raise ValueError("remote summary maintenance count is invalid")
        counts[verdict] = value
    # 维护分类必须把整份清单覆盖完:台数对不上 ⇒ 摘要与清单不是同一份 ⇒ 拒收
    if sum(counts.values()) != inventory_hosts:
        raise ValueError("remote summary inventory size does not match maintenance")

    sampled = active = observed = age = None
    if access_path in REMOTE_SUMMARY_SAMPLING_PATHS:
        sampled = report.get("sampled_hosts")
        active = report.get("active_alerts")
        observed = report.get("observed_at")
        if type(sampled) is not int or sampled < 0 or sampled > inventory_hosts:
            raise ValueError("remote summary sampled hosts is invalid")
        if type(active) is not int or active < 0:
            raise ValueError("remote summary active alerts is invalid")
        if not _finite_number(observed):
            raise ValueError("remote summary observed_at is invalid")
        age = now - observed
        if age < 0 or age > REMOTE_SUMMARY_MAX_AGE_S:
            raise ValueError("remote summary sample is stale or in the future")

    return {
        "source": source,
        "access_path": access_path,
        "inventory_hosts": inventory_hosts,
        "maintenance": counts,
        "sampled_hosts": sampled,
        "active_alerts": active,
        "age_s": age,
    }


def print_remote_summary(report: dict) -> None:
    """渲染远端摘要。按通路能力分档:m4 只有四字段合同,其余带采样合同。"""
    maintenance = report["maintenance"]
    print(f"📡 {report['source']} · {report['access_path']} | font=Menlo size=12")
    print(f"--资产 {report['inventory_hosts']} · 通过 {maintenance['PASS']} | size=11")
    if report["access_path"] in REMOTE_SUMMARY_SAMPLING_PATHS:
        print(f"--采样 {report['sampled_hosts']}/{report['inventory_hosts']}"
              f" · 样本 {fmt_age(report['age_s'])}前 | size=11")
        print(f"--活跃告警 {report['active_alerts']} · 待验 {maintenance['PENDING']}"
              f" · 受阻 {maintenance['BLOCKED']} · 无效 {maintenance['INVALID']} | size=11")


def render_remote_summary() -> None:
    """远程摘要模式:只认远端摘要,不读本地 state、不出动作菜单(出错也不回落本地)。

    失败一律只报「远程摘要不可用」:错误详情可能含远端原文,不外泄。
    """
    print("🖥 远程摘要 | font=Menlo size=12")
    print("---")
    try:
        payload = capture_remote_summary([str(Path.home() / ".local/bin/fleet-ops-summary")],
                                         REMOTE_SUMMARY_TIMEOUT_S)
        report = parse_remote_summary(payload, time.time())
    except (OSError, ValueError, subprocess.SubprocessError):
        print("--⚠️ 远程摘要不可用（采集或校验失败） | size=11 color=orange")
        return
    except Exception:
        # ⚠ 兜底:菜单栏不许被摘要异常炸掉
        print("--⚠️ 远程摘要不可用（采集或校验失败） | size=11 color=orange")
        return
    print_remote_summary(report)


def _v6_open_hits(exp: dict) -> list:
    """收集所有「端口开放」证据(结果段 + 覆盖段),只收安全标识。"""
    hits = set()
    for section, rows in (("results", exp.get("results")), ("coverage", exp.get("coverage"))):
        if not isinstance(rows, dict):
            continue
        for hid, row in rows.items():
            token = _safe_token(hid)
            if not token or not isinstance(row, dict):
                continue
            vantages = row.get("vantages") if section == "coverage" else None
            if isinstance(vantages, dict):
                entries = [entry for entry in vantages.values() if isinstance(entry, dict)]
            else:
                entries = [row]
            for entry in entries:
                for port, state in entry.items():
                    if state != "open":
                        continue
                    port_token = _safe_token(str(port))
                    if port_token:
                        hits.add(f"{token}:{port_token}")
    return sorted(hits)


def _v6_coverage(exp: dict) -> tuple:
    """覆盖是否完整一致 + 已探测台数 + 每台端口数。

    缺 coverage / 缺 vantage / 结果与 status 不一致 ⇒ 判为不完整(不许判「关闭」)。
    """
    coverage = exp.get("coverage")
    if not isinstance(coverage, dict) or not coverage:
        return False, 0, 0
    required = exp.get("required_vantages")
    seen = exp.get("vantages")
    if not isinstance(required, list) or not isinstance(seen, list):
        return False, 0, 0
    required_set = {name for name in required if isinstance(name, str)}
    if not required_set or not required_set.issubset({name for name in seen if isinstance(name, str)}):
        return False, 0, 0
    hosts = 0
    ports = None
    for hid, row in coverage.items():
        if not isinstance(hid, str) or not isinstance(row, dict):
            return False, 0, 0
        status = row.get("status")
        if status not in ("CLOSED", "EXPOSED"):
            return False, 0, 0
        if row.get("complete") is not True:
            return False, 0, 0
        expected, observed = row.get("expected"), row.get("observed")
        if type(expected) is not int or type(observed) is not int or expected != observed:
            return False, 0, 0
        row_vantages = row.get("vantages")
        if not isinstance(row_vantages, dict) or not required_set.issubset(set(row_vantages)):
            return False, 0, 0
        row_ports = set()
        for name in required_set:
            entry = row_vantages.get(name)
            if not isinstance(entry, dict):
                return False, 0, 0
            for port, state in entry.items():
                # 每个 vantage 的每个端口都必须与 summary 状态一致,否则无从判「关闭」
                if status == "CLOSED" and state != "closed":
                    return False, 0, 0
                if status == "EXPOSED" and state != "open":
                    return False, 0, 0
                row_ports.add(port)
        if ports is None:
            ports = len(row_ports)
        elif ports != len(row_ports):
            return False, 0, 0
        hosts += 1
    declared = exp.get("ports")
    if isinstance(declared, list) and declared:
        ports = len(declared)
    if not ports:
        return False, 0, 0
    return True, hosts, ports


def v6_exposure_lines(exp, now: float) -> list:
    """外部探测的入站结论。

    纪律:证据不足 ⇒ 报「未知」,不许折成「已关闭」;陈旧样本不许看起来是当前值。
    """
    if not isinstance(exp, dict):
        return ["--❓ 入站状态未知（快照不可读） | size=11"]
    ts = exp.get("ts")
    if not _finite_number(ts):
        return ["--❓ 入站状态未知（快照时间不可信） | size=11"]
    age = now - ts
    if age < 0:
        return ["--❓ 入站状态未知（快照时间在未来） | size=11"]
    when = fmt_age(age)
    open_hits = _v6_open_hits(exp)
    covered, hosts, ports = _v6_coverage(exp)
    if open_hits:
        # 开放是硬事实:覆盖不全或样本过期也要露出来,只是要标成「上次」
        if age > STALE_AFTER_S:
            return [f"--🟠 上次入站暴露: {' · '.join(open_hits)}（{when}前,样本已过期） | size=11 color=orange"]
        return [f"--🔴 入站暴露: {' · '.join(open_hits)}（{when}前） | size=11 color=red"]
    if not covered:
        return ["--❓ 入站状态未知（覆盖不足,不能判为关闭） | size=11"]
    if age > STALE_AFTER_S:
        return [f"--⏳ 入站样本已过期（{when}前,不作为当前结论） | size=11"]
    return [f"--🛡 入站样本关闭（已探测 {hosts} 台 · 每台 {ports} 个端口 · {when}前） | size=11"]


def discovery_status(record: dict, now: float) -> tuple:
    """Tailnet 设备发现的状态标签 + 是否可以报数。

    只有「最近一次成功样本且仍在有效期内」才报数;读取失败/过期/未取得 ⇒ 不报数
    (没有新鲜成功样本就没有计数可言,读不到 ≠ 没有)。
    """
    status = record.get("status")
    if status == "ok":
        fresh_until = _parse_utc_timestamp(record.get("fresh_until"))
        if fresh_until is None or fresh_until <= now:
            return "样本已过期", False
        return "样本有效", isinstance(record.get("counts"), dict)
    if status == "error":
        return "读取失败", False
    if status == "unavailable":
        return "暂未取得样本", False
    if status == "invalid":
        return "样本无效", False
    if status == "stale":
        return "样本已过期", False
    return "状态未知", False


def print_discovery(hosts: dict, now: float) -> None:
    """Tailnet 设备发现:只报最近一次成功样本的计数,过期/失败就不报数。"""
    rows = [(hid, host["tailnet_device_discovery"]) for hid, host in sorted(hosts.items())
            if isinstance(host, dict) and isinstance(host.get("tailnet_device_discovery"), dict)]
    if not rows:
        return
    print("Tailnet 设备发现 | size=11 color=gray")
    for hid, record in rows:
        label, show_counts = discovery_status(record, now)
        success_at = _parse_utc_timestamp(record.get("last_success_at"))
        age = now - success_at if success_at is not None else None
        suffix = f"（{fmt_age(age)}前）" if age is not None and age >= 0 else ""
        print(f"--{label} · 最近有效样本{suffix} | size=11")
        if not show_counts:
            continue
        counts = record.get("counts") or {}
        present = counts.get("present")
        clue = counts.get("inventory_clue")
        mobile = counts.get("mobile_endpoint")
        if not all(type(value) is int and value >= 0 for value in (present, clue, mobile)):
            continue
        print(f"--发现 {present} 台 · 清单匹配 {clue} 台 · 移动终端 {mobile} 台 | size=11")
        conflict = counts.get("identity_conflict")
        if type(conflict) is int and conflict > 0:
            print(f"--身份冲突 {conflict} 台 | size=11 color=orange")
    print("---")


def main() -> None:
    # 远程摘要模式是显式的:配置内容必须精确等于 remote-summary,写错就当没开(回本地菜单)
    if _read("swiftbar-mode").strip() == REMOTE_SUMMARY_MODE:
        render_remote_summary()
        return
    WOL = wol_table()
    state = load(STATE / "state.json")
    # info 级只进日报,不进菜单栏
    alerts = {k: v for k, v in load(STATE / "alerts.json").items()
              if v.get("status") == "firing" and v.get("severity") in ("warn", "crit")}
    now = time.time()
    silenced = {k for k, v in alerts.items() if v.get("silenced_until", 0) > now}
    live = {k: v for k, v in alerts.items() if k not in silenced}
    crit = sum(v["severity"] == "crit" for v in live.values())
    warn = sum(v["severity"] == "warn" for v in live.values())
    age = state_age(state, now)
    stale = is_stale(state, now)

    hosts = state.get("hosts", {})
    # hub 同步来的旧样本可能尚无名称字段；本机生成投影只补展示，不改样本与动作身份。
    inventory = load(REPO / "generated" / "nodes.json")
    if not isinstance(inventory, dict):
        inventory = {}
    name_nodes = inventory.get("nodes")
    if not isinstance(name_nodes, list):
        name_nodes = []
    names = {n["id"]: n for n in name_nodes
             if isinstance(n, dict) and isinstance(n.get("id"), str) and n["id"]}
    node_type_labels = inventory.get("node_type_labels")
    n_up, summary = host_summary(hosts.values())

    # 菜单栏: 资产可见性 + 异常突出(健康时安静地显示舰队规模)
    if stale:
        head = "🖥 ⚪"
    elif crit:
        head = f"🔴{crit} 🖥{n_up}"
    elif warn:
        head = f"🟡{warn} 🖥{n_up}"
    else:
        head = f"🖥 {n_up}✓"
    print(f"{head} | font=Menlo size=12")
    print("---")

    # 摘要头条(下拉第一屏): 总览 + 数据新鲜度
    if not stale:
        fresh = f"{fmt_age(age)}前" if age is not None else "?"
        print(f"📊 {summary} · 文件更新 {fresh} | size=11 color=gray")
    else:
        print(f"⚠️ 状态文件{'缺失' if age is None else '已过期 ' + fmt_age(age)}(采集器是否在跑?) | color=orange")
        print("---")

    print_centers(hosts, state, now, stale)
    print_discovery(hosts, now)

    if live or silenced:
        print(f"告警 ({len(live)}) | size=11 color=gray")
        for key, v in sorted(live.items(), key=lambda kv: (kv[1]["severity"] != "crit", kv[0])):
            color = "red" if v["severity"] == "crit" else "orange"
            new_mark = " 🆕" if v.get("count", 0) <= 1 else ""  # 首次出现的告警突出
            print(f"{'🔴' if v['severity'] == 'crit' else '🟡'} {key}  ×{v['count']}{new_mark} | color={color} font=Menlo size=12")
            print(f"--{v['msg'][:120]} | size=11")
            print(action("静音 1 小时", "notify.py", "silence", key, "--for", "1h", indent="--"))
            print(action("标记已恢复", "notify.py", "resolve", "--host", v["host"], "--check", v["check"], indent="--"))
        if silenced:
            print(f"已静音 ({len(silenced)}) | size=11 color=gray")
            for key in sorted(silenced):
                print(f"--{key} | size=11 color=gray")
        print("---")
    # HawkUI 阈值告警(面板现算的 custom_alerts, 不通则本节自动消失)
    custom = hawkui_custom_alerts()
    if custom:
        print(f"HawkUI 阈值告警 ({len(custom)}) | size=11 color=orange")
        for a in custom:
            print(f"--🦅 {a.get('host')}: {a.get('metric')} {a.get('op')} {a.get('value')}"
                  f" (阈值 {a.get('threshold')}, {a.get('severity')}) | size=11")
        print("---")

    hosts = state.get("hosts", {})
    for zone in ZONE_ORDER:
        rows = [(hid, h) for hid, h in hosts.items() if h.get("zone") == zone]
        if not rows:
            continue
        context = "上次状态 · " if stale else ""
        print(f"{ZONE_TITLE[zone]}  {context}{zone_head(rows)} | size=11 color=gray")
        for hid, h in sorted(rows):
            meta = names.get(hid, {})
            access_name = meta.get("access_name") or h.get("access_name")
            display_name = meta.get("display_name") or h.get("display_name")
            title = display_name or access_name or hid
            if access_name and access_name != title:
                title += f" · {access_name}"
            projected = project_host(hid, h, state, now)
            sample_age = projected["observation_age_s"]
            sample_when = fmt_age(sample_age) + "前" if sample_age is not None else "未知"
            source = projected["observation_source"]
            carried = " · 沿用" if projected["carried_forward"] else ""
            observation_line = (f"--样本 {sample_when} · 来源 {source.get('collector') or '?'}"
                                f"/{source.get('transport', 'unknown')} · 结果 {projected['observation_result']}{carried}")
            st = h.get("state")
            if st == "up":
                worst = "crit" if "crit" in (h.get("breaches") or {}).values() else \
                        "warn" if "warn" in (h.get("breaches") or {}).values() else None
                dot = {"crit": "🔴", "warn": "🟡"}.get(worst, "🟢")
                # 主行指标表驱动: 顺序/格式来自 state["_metrics"] 投影(collect 从
                # config/metrics.toml 生成, py3.9 插件纯消费); 旧 state 用内置兜底
                mcfg = state.get("_metrics") or DEFAULT_METRICS
                bits = []
                for k, c in sorted(mcfg.items(), key=lambda kv: kv[1].get("order", 99)):
                    fmt = c.get("render", "")
                    v = h.get(k)
                    if not fmt or v is None:
                        continue
                    try:
                        bits.append(fmt.format(v=v, b=bar8(v)))
                    except (ValueError, TypeError):
                        pass
                if h.get("egress") is False:
                    bits.append("⛔无外网")
                color = {"crit": "red", "warn": "orange"}.get(worst, "")
                print(f"{dot} {title} {h['tier']}  {' '.join(bits)} | font=Menlo size=12 {('color=' + color) if color else ''}")
                # 子菜单: 网速/swap/探针延迟 + CPU 趋势(2026-11-04)
                sub = []
                if "net_rx_kbps" in h:
                    sub.append(f"↑{fmt_rate(h['net_tx_kbps'])} ↓{fmt_rate(h['net_rx_kbps'])}")
                if "swap_used_pct" in h:
                    sub.append(f"swap {h['swap_used_pct']:.0f}%")
                if "probe_ms" in h:
                    sub.append(f"{h['probe_ms']:.0f}ms")
                if sub:
                    print(f"--{'  '.join(sub)} | size=11")
                spark = cpu_sparkline(hid)
                if spark:
                    print(f"--CPU {spark} | size=11 font=Menlo")
            elif st == "noaccess":
                print(f"🟠 {title} {h['tier']}  无法采集 | font=Menlo size=12 color=orange")
                print(f"--{h.get('reason', '')[:100]} | size=11")
            elif st == "down":
                if h.get("observation_result") == "relay_unreachable":
                    # ⚠⚠⚥ 节点**在线**, 只是跨区 DERP 中继路径不通(台账 §0.73)
                    #   ⇒ ⇒ 不许用红色喊「不可达」⇒ ⇒ 那会让人去查电、查机器
                    print(f"🟠 {title} {h['tier']}  中继路径不可达(节点在线) | font=Menlo size=12 color=orange")
                else:
                    label = "采集超时" if h.get("observation_result") == "timeout" else "不可达"
                    print(f"🔴 {title} {h['tier']}  {label} | font=Menlo size=12 color=red")
                print(f"--{h.get('reason', '')[:100]} | size=11")
            else:
                label = "已跳过" if st == "skipped" else "状态未知"
                print(f"⚪ {title} {h['tier']}  {label} | font=Menlo size=12 color=gray")
                reason = h.get("reason")
                if isinstance(reason, str):
                    detail = " ".join(reason.replace("|", " ").split())[:100]
                    if detail:
                        print(f"--{detail} | size=11")
            print(f"--资产 ID: {hid} | size=11 color=gray")
            labels = node_type_names(meta, node_type_labels)
            if labels:
                print(f"--节点类型 {' · '.join(labels)} | size=11 color=gray")
            print(observation_line + " | size=11 color=gray")
            addr = address_line(meta)
            if addr:
                print(addr)
            # ssh 一键直达: 本机 iTerm 开窗连过去(必须本机执行, 不走 action() 的 hub 转发)
            print(ssh_menu(hid))
            ident = identify_menu(hid, meta, st)
            if ident:
                print(ident)
            # WOL 一键唤醒: 有 wol_mac 的物理机在 down/noaccess 时显示(lab 网段机器经 bot-01 中继广播)
            if st in ("down", "noaccess") and hid in WOL:
                print(action(f"🔔 WOL 唤醒 {hid}", "wol.py", "--relay", "bot-01", "--host", hid, indent="--"))
        print("---")

    # IPv6:出站是否可用 + 外部探测的暴露结果
    v6_rows = [(hid, h) for hid, h in hosts.items() if "v6_egress" in h]
    exp = load(STATE / "v6_exposure.json")
    if v6_rows or exp:
        print("IPv6 | size=11 color=gray")
        for hid, h in sorted(v6_rows):
            print(f"--{'✅' if h['v6_egress'] else '➖'} {hid} 出站 {'可用' if h['v6_egress'] else '不可用'} | size=11")
        if exp:
            for line in v6_exposure_lines(exp, now):
                print(line)
        print("---")

    # 任务事件:每个 (机器, 任务) 最近一次若是失败(24 小时内)就列出来
    jobs = []
    for name in ("jobs.jsonl", "jobs-all.jsonl", "jobs-hub.jsonl"):
        try:
            lines = (STATE / name).read_text().splitlines()[-400:]
        except OSError:
            lines = []
        for line in lines:
            try:
                jobs.append(json.loads(line))
            except ValueError:
                continue
    last = {}
    for r in sorted(jobs, key=lambda r: r.get("ts", 0)):
        last[(r.get("host", "?"), r.get("job", "?"))] = r
    bad_jobs = [r for r in last.values() if r.get("status") == "fail" and now - r.get("ts", 0) < 86400]
    if bad_jobs:
        print(f"任务失败 ({len(bad_jobs)}) | size=11 color=gray")
        for r in sorted(bad_jobs, key=lambda r: -r["ts"]):
            print(f"--🟠 {r.get('host')}/{r.get('job')} rc={r.get('rc', '?')} ({fmt_age(now - r['ts'])}前) | size=11")
        print("---")

    # 清单漂移(drift_check.py 每小时在 hub 上写 drift.json)
    drift = load(STATE / "drift.json").get("findings", [])
    drift = [f for f in drift if f.get("kind") != "tailscale-unavailable"]
    if drift:
        print(f"清单漂移 ({len(drift)}) | size=11 color=gray")
        for f in drift:
            print(f"--{'🟡' if f.get('severity') == 'warn' else '⚪️'} {f.get('msg')} | size=11")
        print("---")

    print(action("立即采集并告警", "collect.py", "--notify"))
    print(action("重新检查心跳", "heartbeat.py", "check", "--notify"))
    print("🦅 打开 HawkUI 面板 | bash=/usr/bin/open param1=http://127.0.0.1:3000 terminal=false")
    print(f"🏷️ 打开物理标签手册 | bash=/usr/bin/open param1={REPO / 'docs' / 'PHYSICAL-LABELS.md'} terminal=false")
    print(f"📋 打开舰队总清单 | bash=/usr/bin/open param1={REPO / 'generated' / 'INVENTORY.md'} terminal=false")
    print(f"🧭 打开 OPS 文档索引 | bash=/usr/bin/open param1={REPO / 'docs' / 'INDEX.md'} terminal=false")
    print("🔄 立即刷新 SwiftBar | bash=/usr/bin/open param1=swiftbar://refreshallplugins terminal=false")
    print(f"打开仓库目录 | bash=/usr/bin/open param1={REPO} terminal=false")
    print(f"打开告警历史 | bash=/usr/bin/open param1={STATE / 'events.jsonl'} terminal=false")
    print(f"打开任务事件 | bash=/usr/bin/open param1={STATE / 'jobs.jsonl'} terminal=false")
    if state.get("ts"):
        print(f"文件更新 {fmt_age(age) if age is not None else '未知'} 前 · 写入机 {state.get('collector') or '?'} | size=11 color=gray")


if __name__ == "__main__":
    main()
