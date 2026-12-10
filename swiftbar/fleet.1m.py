#!/usr/bin/env python3
# <xbar.title>Fleet Ops</xbar.title>
# <xbar.desc>多机运维抓手:告警、机器状态、IPv6 暴露、一键操作。只读 fleet-ops 写出的状态文件。</xbar.desc>
# <swiftbar.hideAbout>true</swiftbar.hideAbout>
# <swiftbar.hideRunInTerminal>true</swiftbar.hideRunInTerminal>
# <swiftbar.hideLastUpdated>false</swiftbar.hideLastUpdated>
"""SwiftBar 插件。只用标准库（兼容 macOS 自带 Python 3.9），默认只读本地状态。

fleet-ops 配置 swiftbar-mode 为 remote-summary 时，仅调用已有授权的只读摘要入口，
以有限超时读取数据，不调度采集或展示管理动作。

安装:  ln -s ~/Project/fleet-ops/swiftbar/fleet.1m.py ~/.config/swiftbar-plugins/fleet.1m.py
"""
from __future__ import annotations

import json
import os
import re
import selectors
import shlex
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime
from collections import Counter
from collections.abc import Iterable
from contextlib import closing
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
# cycle.sh 每小时执行一次入站探测，容许一轮调度延迟。
V6_EXPOSURE_STALE_AFTER_S = 2 * 60 * 60
REMOTE_SUMMARY_SOURCE = "unit-mac-03"
REMOTE_SUMMARY_PATHS = ("b-https", "a-https", "a-ssh", "m4-ssh")
# 既有入口的 B HTTPS、A HTTPS、A TCP/SSH、M4 SSH 预算共 36 秒。
REMOTE_SUMMARY_TIMEOUT_S = 38
REMOTE_SUMMARY_LIMIT = 8192
REMOTE_SUMMARY_MAX_AGE_S = 900
REMOTE_SUMMARY_FUTURE_SKEW_S = 30
REMOTE_SUMMARY_STATES = (
    ("PASS", "通过"), ("PENDING", "待验"), ("BLOCKED", "受阻"), ("INVALID", "无效"),
)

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
    """展示采集器状态。无法连接和无权限都计入探测失败。"""
    counts = Counter()
    for host in hosts:
        state = host.get("state")
        counts[state if isinstance(state, str) else "unknown"] += 1
    total = sum(counts.values())
    online = counts["up"]
    failed = counts["down"] + counts["noaccess"]
    skipped = counts["skipped"]
    unknown = total - online - failed - skipped
    parts = [f"在线 {online}/{total}", f"探测失败 {failed}", f"跳过 {skipped}"]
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


def v6_closed(exp, results, coverage):
    ports = exp.get("ports")
    required = exp.get("required_vantages")
    observed_vantages = exp.get("vantages")
    if (not isinstance(ports, list) or not ports
            or any(type(port) is not int or not 1 <= port <= 65535 for port in ports)
            or len(set(ports)) != len(ports)
            or not isinstance(required, list) or not required
            or any(not isinstance(name, str) or not name for name in required)
            or len(set(required)) != len(required)
            or not isinstance(observed_vantages, list)
            or any(not isinstance(name, str) for name in observed_vantages)
            or sorted(observed_vantages) != sorted(required)):
        return False
    if exp.get("status") != "CLOSED" or not results or results.keys() != coverage.keys():
        return False
    closed_ports = {str(port): "closed" for port in ports}
    expected = len(required) * len(ports)
    for host, merged in results.items():
        row = coverage[host]
        if merged != closed_ports or not isinstance(row, dict):
            return False
        if (row.get("status") != "CLOSED" or row.get("complete") is not True
                or type(row.get("expected")) is not int or row["expected"] != expected
                or type(row.get("observed")) is not int or row["observed"] != expected
                or row.get("vantages") != {name: closed_ports for name in required}):
            return False
    return True


def v6_exposure_line(exp, now):
    results = field(exp, "results")
    results = results if isinstance(results, dict) else {}
    coverage = field(exp, "coverage")
    coverage = coverage if isinstance(coverage, dict) else {}
    ts = field(exp, "ts")
    age = now - ts if type(ts) in (int, float) and 0 < ts <= now else None
    stale = age is not None and age > V6_EXPOSURE_STALE_AFTER_S
    when = f"{fmt_age(age)}前" if age is not None else "时间未知"
    opened = {}
    for host in results.keys() | coverage.keys():
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", host):
            continue
        by_vantage = field(coverage.get(host), "vantages")
        rows = [results.get(host)]
        if isinstance(by_vantage, dict):
            rows.extend(by_vantage.values())
        open_ports = {int(port) for row in rows if isinstance(row, dict)
                      for port, state in row.items() if state == "open"
                      and re.fullmatch(r"[1-9][0-9]{0,4}", port) and int(port) <= 65535}
        if open_ports:
            opened[host] = sorted(open_ports)
    if opened:
        label = "上次入站暴露" if stale or age is None else "入站暴露"
        return f"--🔴 {label}：{dict(sorted(opened.items()))}（{when}） | color=red size=11"
    if stale:
        return f"--⚠️ 入站样本已过期（{when}） | size=11"
    if age is not None and v6_closed(exp, results, coverage):
        scope = f"已探测 {len(results)} 台 · 每台 {len(exp['ports'])} 个端口"
        return f"--🛡 入站样本关闭（{scope}，{when}） | size=11"
    return f"--➖ 入站状态未知（{when}） | size=11"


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


def valid_summary_count(value):
    return type(value) is int and 0 <= value < 2 ** 53


def capture_remote_summary(command, timeout):
    deadline = time.monotonic() + timeout
    process = subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    output = bytearray()
    reaped = False
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    raise subprocess.TimeoutExpired(command, timeout)
                chunk = os.read(process.stdout.fileno(), REMOTE_SUMMARY_LIMIT + 1 - len(output))
                if not chunk:
                    break
                output.extend(chunk)
                if len(output) > REMOTE_SUMMARY_LIMIT:
                    raise ValueError
        returncode = process.wait(timeout=max(0, deadline - time.monotonic()))
        reaped = True
        if returncode != 0:
            raise ValueError
        return bytes(output)
    finally:
        process.stdout.close()
        if not reaped:
            # 失败时关闭摘要进程及同组子进程，清理等待仍受限。
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass


def print_remote_summary() -> None:
    reader = Path.home() / ".local/bin/fleet-ops-summary"
    sample_line = None
    try:
        output = capture_remote_summary([str(reader)], REMOTE_SUMMARY_TIMEOUT_S)
        report = json.loads(output.decode("utf-8"))
        if not isinstance(report, dict) or report.get("source") != REMOTE_SUMMARY_SOURCE:
            raise ValueError
        path = report.get("access_path")
        if path not in REMOTE_SUMMARY_PATHS:
            raise ValueError
        inventory = report.get("inventory_hosts")
        tallies = report.get("maintenance")
        if (not valid_summary_count(inventory) or inventory == 0 or not isinstance(tallies, dict)
                or tallies.keys() != {state for state, _ in REMOTE_SUMMARY_STATES}
                or not all(valid_summary_count(count) for count in tallies.values())
                or sum(tallies.values()) != inventory):
            raise ValueError
        if path != "m4-ssh":
            sampled = report.get("sampled_hosts")
            alerts = report.get("active_alerts")
            observed = report.get("observed_at")
            now = time.time()
            if (
                not valid_summary_count(sampled) or sampled > inventory or not valid_summary_count(alerts)
                or type(observed) not in (int, float) or observed <= 0
                or not now - REMOTE_SUMMARY_MAX_AGE_S <= observed <= now + REMOTE_SUMMARY_FUTURE_SKEW_S
            ):
                raise ValueError
            age = fmt_age(max(0, now - observed))
            sample_line = f"采样 {sampled}/{inventory} · 样本 {age}前 · 活跃告警 {alerts} | size=11"
    except (OSError, ValueError, RecursionError, subprocess.TimeoutExpired):
        print("🖥 ⚪ | font=Menlo size=12")
        print("---")
        print("远程摘要不可用 | size=11 color=gray")
        return

    print(f"🖥 {inventory} · 只读 | font=Menlo size=12")
    print("---")
    print(f"运维摘要 · 来源 {REMOTE_SUMMARY_SOURCE} · 路径 {path} | size=11 color=gray")
    print(f"资产 {inventory} · " + " · ".join(f"{label} {tallies[state]}" for state, label in REMOTE_SUMMARY_STATES)
          + " | size=11")
    if sample_line is not None:
        print(sample_line)


def main() -> None:
    if _read("swiftbar-mode") == "remote-summary":
        print_remote_summary()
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
        print(v6_exposure_line(exp, now))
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

    discovery = hosts.get("infra-ops-01", {}).get("tailnet_device_discovery")
    if (isinstance(discovery, dict) and discovery.get("source") == "infra-ops-01"
            and discovery.get("scope") == "tailnet_device_discovery"):
        labels = {"ok": "样本有效", "stale": "样本已过期", "error": "读取失败",
                  "invalid": "样本无效", "unavailable": "暂未取得样本"}
        try:
            expiry = datetime.fromisoformat(discovery["fresh_until"]).timestamp()
            observed = datetime.fromisoformat(discovery["last_success_at"]).timestamp()
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            expiry = observed = 0
        status = discovery.get("status")
        if status == "ok" and expiry <= now:
            status = "stale"
        print("Tailnet 设备发现 | size=11 color=gray")
        sampled = f" · 最近有效样本 {fmt_age(now - observed)}前" if 0 < observed <= now else ""
        print(f"--{labels.get(status, '状态未知')}{sampled} | size=11")
        counts = discovery.get("counts")
        keys = ("present", "inventory_clue", "server_candidate", "mobile_endpoint", "identity_conflict")
        if (status == "ok" and isinstance(counts, dict)
                and all(type(counts.get(k)) is int and counts[k] >= 0 for k in keys)):
            print(f"--发现 {counts['present']} 台 · 清单匹配 {counts['inventory_clue']} 台 | size=11")
            print(f"--服务器候验 {counts['server_candidate']} 台 · 移动终端 {counts['mobile_endpoint']} 台 · 身份冲突 {counts['identity_conflict']} 台 | size=11")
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
