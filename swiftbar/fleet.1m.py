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
import os
import shlex
import shutil
import sys
import time
from pathlib import Path
from urllib.request import urlopen

REPO = Path(os.path.realpath(__file__)).parent.parent  # 经软链也能找到仓库
sys.path.insert(0, str(REPO))
from hawkui.observation import is_stale, project_host, state_age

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


def zone_head(zone_rows: list) -> str:
    """组头摘要: 组健康比 + up 机器的 CPU 均值(正常的安静, 异常的突出)。"""
    up_rows = [h for _, h in zone_rows if h.get("state") == "up"]
    bad = len(zone_rows) - len(up_rows)
    cpus = [h["cpu_used_pct"] for h in up_rows if "cpu_used_pct" in h]
    parts = [f"{len(up_rows)}/{len(zone_rows)}"]
    if bad:
        parts.append(f"⚠️{bad}")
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


def main() -> None:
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
    n_up = sum(1 for h in hosts.values() if h.get("state") == "up")
    n_bad = len(hosts) - n_up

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
        print(f"📊 {n_up} up · {n_bad} 未成功 · 文件更新 {fresh} | size=11 color=gray")
    else:
        print(f"⚠️ 状态文件{'缺失' if age is None else '已过期 ' + fmt_age(age)}(采集器是否在跑?) | color=orange")
        print("---")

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
        print(f"{ZONE_TITLE[zone]}  {zone_head(rows)} | size=11 color=gray")
        for hid, h in sorted(rows):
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
                print(f"{dot} {hid:<14} {h['tier']}  {' '.join(bits)} | font=Menlo size=12 {('color=' + color) if color else ''}")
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
                print(f"🟠 {hid:<14} {h['tier']}  无法采集 | font=Menlo size=12 color=orange")
                print(f"--{h.get('reason', '')[:100]} | size=11")
            elif st == "down":
                label = "采集超时" if h.get("observation_result") == "timeout" else "不可达"
                print(f"🔴 {hid:<14} {h['tier']}  {label} | font=Menlo size=12 color=red")
                print(f"--{h.get('reason', '')[:100]} | size=11")
            else:
                print(f"⚪ {hid:<14} {h['tier']}  未采集 | font=Menlo size=12 color=gray")
            print(observation_line + " | size=11 color=gray")
            # ssh 一键直达: 本机 iTerm 开窗连过去(必须本机执行, 不走 action() 的 hub 转发)
            print(f"--⌨️ ssh 连接 | bash=/usr/bin/python3 param1={REPO}/tools/open_ssh.py "
                  f"param2={hid} terminal=false refresh=false")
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
            opened = {hid: [p for p, s in r.items() if s == "open"] for hid, r in exp.get("results", {}).items()}
            bad = {k: v for k, v in opened.items() if v}
            when = fmt_age(now - exp["ts"]) if exp.get("ts") else "?"
            if bad:
                print(f"--🔴 入站暴露: {bad} ({when}前) | color=red size=11")
            else:
                print(f"--🛡 外部探测入站全部关闭 ({when}前) | size=11")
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
    print("🦅 打开 HawkUI 面板 | bash=/usr/bin/open param1=http://localhost:3000 terminal=false")
    print(f"打开仓库目录 | bash=/usr/bin/open param1={REPO} terminal=false")
    print(f"打开告警历史 | bash=/usr/bin/open param1={STATE / 'events.jsonl'} terminal=false")
    print(f"打开任务事件 | bash=/usr/bin/open param1={STATE / 'jobs.jsonl'} terminal=false")
    if state.get("ts"):
        print(f"文件更新 {fmt_age(age) if age is not None else '未知'} 前 · 写入机 {state.get('collector') or '?'} | size=11 color=gray")


if __name__ == "__main__":
    main()
