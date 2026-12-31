#!/opt/homebrew/bin/python3.13
# /// script
# requires-python = ">=3.11"
# ///
"""清单漂移检查:清单(inventory/hosts.toml)与现实是否还一致。

  drift_check.py [--notify] [--json]

检查项:
  unregistered   tailnet 里在线、但清单里找不到的机器(muse 就是这样被发现的)
  stale-offline  tailnet 里离线超过 30 天、清单里却没有 —— 多半是遗留设备,提示清理
  missing        清单里 active 且 reach=tailnet 的机器,tailnet 里没有对应节点
  key-expiry     清单里在册节点(未打 Tag)的 Tailnet 密钥将在 30/7 天内过期或已过期
  generated      generated/ 与清单不一致(忘了 make gen)
  expiry-calendar 到期真源(config/expiry.toml)与人读日历(docs/OPERATIONS-CALENDAR.md)对不上
  collect-launch 中枢的 collect 步被改回「经 uv 包装启动」⇒ ⇒ launchd 下访问实验室网段
                会被系统拒绝(errno=65)⇒ ⇒ 16 台 lab 机整体假 down ⇒ ⇒ 这条只在中枢上查
  swap-residue  swap 占用高位但当前没有内存压力 ⇒ ⇒ 历史换出残留, 这条 swap 告警紧迫度低
                (只报警不抑制; 只在中枢上查)
  obs-jobs      中枢上装着的每个 com.fleetops.* 观测作业都要有归属(要么在作业表, 要么在豁免表)
                ⇒ ⇒ 漏项当场喊出来(只在中枢上查)
  observer-refusal 采集器拒收的固定观察者机器 ⇒ ⇒ 本地配置/身份校验没过 ⇒ ⇒ 永不自愈
                ⇒ ⇒ 必须 crit(只在中枢上查)
  cron-entries   crontab 里引用的 com.fleetops.* 必须有归属, 且引用的仓内脚本必须存在
                ⇒ ⇒ 引用了不存在的脚本 = 这条 cron 每次都失败 = 静默无效(只在中枢上查)
  hub-crontab    中枢 crontab ↔ config/hub-crontab.toml 的**双向**对账(§0.54)
                ⇒ ⇒ 声明了但实机没有 = 那条作业已经死了(crit)
                ⇒ ⇒ 实机在跑但仓里没主人 = 没人管它(warn)⇒ ⇒ 这正是要治的病
                ⇒ ⇒ 同一「命令身份」出现两次 = 它会跑两遍(warn)
                (只在中枢上查)
  station-gateway 站网关(第三层)不可达 ⇒ ⇒ **判据裁定凭据存在且证据齐全**才纳入告警面
                ⇒ ⇒ 凭据不存在 = 有意未裁定 ⇒ ⇒ 不报 finding(零噪声), 但报告写明「未纳入告警面」
                ⇒ ⇒ 连续 confirm 个样本都不可达才 crit; 判不了 ⇒ ⇒ warn, 绝不报「可达」
                ⇒ ⇒ 同一检查项还盯**数据源**: 观测器多久没出样本(§0.52)⇒ ⇒ 停了会喊
                (只在中枢上查; 台账 §0.31 / §0.49 / §0.50 / §0.52)

结果写 <state>/drift.json,供 sync-drift.py 或 SwiftBar 读取;--notify 时用 notify 去重发出,
问题消失后自动恢复。只读,不改任何机器。
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
import tomllib
from datetime import datetime, timezone
from pathlib import Path

import notify
from fleetlib import (CONFIG, MOBILE_ENDPOINT_NAME, REPO, SWAP_RESIDUE_GROUP, load_inventory, load_toml,
                     local_config_dir, local_host_id, state_dir, swap_residue_assessment)

# 第三层(站网关)的判据逻辑住在判据评估器里 ⇒ ⇒ 这里**只取用**它, 不另写一套口径
# ⇒ ⇒ 免得「评估器认的判据」与「告警侧认的判据」悄悄分叉(SSOT)。
try:
    from station_gateway_criterion import (DECISION_FILE, evaluate_criterion_state,
                                           parse_sample_ts, validate_decision)
except ImportError as _exc:  # ⚠ fail-closed: 判据模块读不到 ⇒ ⇒ 报「不可判」, 不报「正常」
    DECISION_FILE = "station-gateway-criterion.json"
    _STATION_IMPORT_ERROR = str(_exc)

    def validate_decision(artifact):  # type: ignore[misc]
        return False, f"判据模块导入失败: {_STATION_IMPORT_ERROR}"

    def evaluate_criterion_state(samples, criteria, confirm=2):  # type: ignore[misc]
        return {"state": "undeterminable", "why": f"判据模块导入失败: {_STATION_IMPORT_ERROR}"}

    def parse_sample_ts(ts):  # type: ignore[misc]
        return None
else:
    _STATION_IMPORT_ERROR = None

# ⚠ 中枢 crontab 的声明化清单(§0.54)⇒ ⇒ 判据逻辑住在 tools/hub_crontab.py 里
#   ⇒ ⇒ 这里**只取用**它, 不另写一套对账口径(SSOT)。
#   ⚠ 导入失败 ⇒ ⇒ fail-closed: 报「不可判」, 绝不报「一致」。
try:
    import hub_crontab as _hub_crontab
except ImportError as _hub_exc:  # noqa: E402
    _hub_crontab = None
    _HUB_CRONTAB_IMPORT_ERROR = str(_hub_exc)
else:
    _HUB_CRONTAB_IMPORT_ERROR = None

STALE_DAYS = 30
KEY_EXPIRY_WARN_DAYS = 30
KEY_EXPIRY_CRIT_DAYS = 7
CLI_CANDIDATES = (Path.home() / ".local/bin/tailscale", Path("/opt/homebrew/bin/tailscale"),
                  Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale"))

# 到期面: 真源 config/expiry.toml ↔ 人读投影 docs/OPERATIONS-CALENDAR.md(2026-12-09 加)
EXPIRY_CONFIG = CONFIG / "expiry.toml"
CALENDAR_DOC = REPO / "docs" / "OPERATIONS-CALENDAR.md"
CALENDAR_ONCE_SECTION = "一次性到期"
CALENDAR_PERIODIC_SECTION = "周期事件"
CYCLE_SCRIPT = REPO / "tools" / "cycle.sh"
COLLECT_SCRIPT = "tools/collect.py"
LAB_LAN_HUB = "unit-mac-03"
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MONTHLY_RE = re.compile(r"^每月\s*(\d{1,2})\s*日$")


def tailscale_json() -> dict | None:
    exe = shutil.which("tailscale") or next((str(p) for p in CLI_CANDIDATES if p.exists()), None)
    if not exe:
        return None
    try:
        r = subprocess.run([exe, "status", "--json"], capture_output=True, timeout=20)
        return json.loads(r.stdout) if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _names(h: dict) -> set[str]:
    out = {h["id"], *h.get("aliases", [])}
    for k in ("tailnet_name", "tailnet_ip", "ssh_alias", "access_name"):
        if h.get(k):
            out.add(h[k])
    return {x.lower() for x in out}


def _peer_names(p: dict) -> set[str]:
    names = {str(p.get("HostName", "")).lower(), *[str(i) for i in p.get("TailscaleIPs", [])]}
    dns = str(p.get("DNSName", "")).lower().rstrip(".")
    if dns:
        names.add(dns.split(".")[0])
    return {n for n in names if n}


def _age_days(ts: str | None, now: float) -> float | None:
    if not ts or ts.startswith("0001"):
        return None
    try:
        return (now - datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()) / 86400
    except ValueError:
        return None


def _days_until(ts: str | None, now: float) -> float | None:
    age = _age_days(ts, now)
    return None if age is None else -age


def key_expiry_findings(peers: list[dict], hosts: list[dict], now: float) -> list[dict]:
    """检测在册 Tailnet 节点（未打 Tag）的密钥临期或已过期，防止 180 天集中掉网。"""
    out: list[dict] = []
    for h in hosts:
        if h.get("status") not in ("active", "optional") or h.get("reach") != "tailnet":
            continue
        matches = [p for p in peers if _names(h) & _peer_names(p)]
        if len(matches) != 1:
            continue
        p = matches[0]
        if p.get("Tags"):
            continue
        days_left = _days_until(p.get("KeyExpiry"), now)
        if days_left is None or days_left > KEY_EXPIRY_WARN_DAYS:
            continue
        exp_date = str(p.get("KeyExpiry"))[:10]
        if days_left <= 0:
            out.append({"kind": "key-expiry", "key": h["id"], "severity": "crit",
                        "msg": f"{h['id']} Tailnet 密钥已于 {exp_date} 过期，需重新认证或改用 Tag/关闭过期"})
        elif days_left <= KEY_EXPIRY_CRIT_DAYS:
            out.append({"kind": "key-expiry", "key": h["id"], "severity": "crit",
                        "msg": f"{h['id']} Tailnet 密钥将于 {exp_date} 过期（仅剩 {days_left:.0f} 天），请尽快续期或改用 Tag"})
        else:
            out.append({"kind": "key-expiry", "key": h["id"], "severity": "warn",
                        "msg": f"{h['id']} Tailnet 密钥将于 {exp_date} 过期（剩 {days_left:.0f} 天），建议关闭过期或打 Tag"})
    return out


def tailnet_name_readings(peers: list[dict] | None, hosts: list[dict]) -> list[dict]:
    """独立核 MagicDNS 名称，IP 只用来定位节点，不能替名称判定绿。

    DNSName 是机器名的实测面；HostName 可仍是旧 OS 名。缺 CLI/节点/DNS 或
    多个节点同时匹配均为 UNKNOWN，避免把身份歧义说成成功。
    """
    rows = []
    for h in hosts:
        expected = h.get("tailnet_name")
        if not expected:
            continue
        row = {"id": h["id"], "expected": expected, "actual": None, "state": "UNKNOWN"}
        if peers is None:
            row["reason"] = "tailscale-unavailable"
        else:
            matches = [p for p in peers if _names(h) & _peer_names(p)]
            if len(matches) != 1:
                row["reason"] = "peer-missing" if not matches else "ambiguous-peer"
            else:
                dns = str(matches[0].get("DNSName") or "").rstrip(".").casefold()
                if not dns or "." not in dns or not dns.split(".")[0]:
                    row["reason"] = "dns-name-missing"
                else:
                    row["actual"] = dns.split(".")[0]
                    row["state"] = "MATCH" if row["actual"] == expected.rstrip(".").casefold() else "DRIFT"
        rows.append(row)
    return rows


def _tailnet_ignored() -> set[str]:
    """读 config/tailnet-ignore.toml 的豁免名单（小写）。

    为什么要有豁免机制：某些设备确实在 tailnet 里，但本轨既不纳管、
    也不该让它们持续产生 unregistered 噪音（例：无 SSH 入口的机器）。
    ⚠ 每项必须带 reason/decided_by/date，见文件内说明。
    读不到该文件 ⇒ 返回空集（不豁免任何东西，fail-open 到"照常告警"）。
    """
    try:
        cfg = load_toml(CONFIG / "tailnet-ignore.toml")
    except Exception:  # noqa: BLE001
        return set()
    return {str(x.get("name", "")).lower()
            for x in (cfg.get("ignore") or []) if x.get("name")}


def _is_mobile_endpoint(names: set[str]) -> bool:
    """移动终端(iPhone 等)按命名计划不入服务器 inventory ⇒ 不算"未登记"漂移。"""
    return any(MOBILE_ENDPOINT_NAME.match(n) for n in names)


def compare(peers: list[dict], hosts: list[dict], *, now: float | None = None) -> list[dict]:
    """纯函数:返回问题列表 [{kind, key, severity, msg}]。"""
    now = time.time() if now is None else now
    findings: list[dict] = []
    known = {n for h in hosts for n in _names(h)}
    ignored = _tailnet_ignored()
    for p in peers:
        pn = _peer_names(p)
        if pn & known:
            continue
        if _is_mobile_endpoint(pn):
            continue
        # 已知豁免（config/tailnet-ignore.toml，每项必须带理由/日期/定夺人）
        if pn & ignored:
            continue
        name = p.get("HostName") or sorted(pn)[0]
        if p.get("Online"):
            findings.append({"kind": "unregistered", "key": name, "severity": "warn",
                             "msg": f"tailnet 在线节点 {name} 不在清单里(先登记或移除)"})
        else:
            age = _age_days(p.get("LastSeen"), now)
            if age is not None and age > STALE_DAYS:
                findings.append({"kind": "stale-offline", "key": name, "severity": "info",
                                 "msg": f"tailnet 节点 {name} 离线 {age:.0f} 天且不在清单里,疑似遗留设备"})
    seen = {n for p in peers for n in _peer_names(p)}
    for h in hosts:
        if h.get("status") == "active" and h.get("reach") == "tailnet" and not (_names(h) & seen):
            findings.append({"kind": "missing", "key": h["id"], "severity": "info",
                             "msg": f"清单里的 {h['id']} 在 tailnet 里找不到对应节点"})
    for reading in tailnet_name_readings(peers, hosts):
        if reading["state"] == "DRIFT":
            findings.append({"kind": "tailnet-name", "key": reading["id"], "severity": "warn",
                             "msg": f"{reading['id']} MagicDNS 名称漂移: 登记 {reading['expected']}，实测 {reading['actual']}"})
        elif reading["state"] == "UNKNOWN":
            findings.append({"kind": "tailnet-name-unknown", "key": reading["id"], "severity": "info",
                             "msg": f"{reading['id']} MagicDNS 名称未能核实: {reading['reason']}"})
    findings += key_expiry_findings(peers, hosts, now)
    return findings


def is_collector() -> bool:
    """本机是否就是采集中枢(本机身份 == hub 身份)。

    known_hosts 覆盖只在真正发起 SSH 采集的机器上有意义 —— 非中枢节点(如随身 MBP)
    本来就不采集, 在它上面查 known_hosts 只会产出假缺口。
    """
    try:
        cfg = local_config_dir()
        me = (cfg / "host").read_text().strip()
        hub = (cfg / "hub").read_text().strip()
    except OSError:
        return False
    return bool(me) and me == hub


def _known_host_key(target: str, path: Path) -> bool:
    """known_hosts 里是否登记了该主机名/IP。用 ssh-keygen -F 以兼容哈希条目。"""
    try:
        r = subprocess.run(["ssh-keygen", "-F", target, "-f", str(path)],
                           capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0 and bool(r.stdout.strip())


def known_hosts_gaps(hosts: list[dict], path: Path | None = None, key_lookup=None,
                     local_id: str | None = None) -> list[dict]:
    """清单改了接入方式但 known_hosts 没跟上 ⇒ 采集全线 Host key verification failed。

    2026-12-03 实测: 清单把 bot-02..08 从"LAN + 跳板"改成"直连 tailnet"后, 采集中枢的
    known_hosts 里没有这些新地址的键; 而采集器强制 StrictHostKeyChecking=yes(不盲信新主机),
    七台同时 noaccess, 采集面直接塌一块。这道闸把"改清单"与"重种主机键"绑在一起。
    判据与 tools/inventory_gen.py 生成 ssh_config 的规则一致(跳过 unregistered/proposed/
    windows/alias, tailnet 取 tailnet_ip, 其余取 lan_ip)。
    """
    p = path or (Path.home() / ".ssh" / "known_hosts")
    lookup = key_lookup or (lambda target: _known_host_key(target, p))
    gaps: list[dict] = []
    for h in hosts:
        # 采集器对本机走本地 shell(tools/collect.py probe_host), 从不 SSH 自己
        # ⇒ 本机条目不需要主机键, 否则中枢会被自己的闸门报成假缺口。
        if local_id and h.get("id") == local_id:
            continue
        if h.get("status") in ("unregistered", "proposed") or h.get("os") == "windows":
            continue
        if h.get("reach") == "alias":
            continue
        # 清单没声明 SSH 入口的机器按契约不采集(见 tools/collect.py pick_ssh_name),
        # 不需要主机键 —— 否则会把"按契约不采集"误报成缺口。
        if not (h.get("ssh_alias") or h.get("ssh_user")):
            continue
        target = h.get("tailnet_ip") if h.get("reach") == "tailnet" else h.get("lan_ip")
        if not target or lookup(target):
            continue
        gaps.append({"kind": "known-hosts", "key": h["id"], "severity": "warn",
                     "msg": f"{h['id']} 的接入地址 {target} 未登记主机键 ⇒ 采集会 Host key "
                            f"verification failed(重种: 先用旧路径与新路径双向抓键比对一致, "
                            f"再追加到 ~/.ssh/known_hosts)"})
    return gaps


def generated_stale() -> bool:
    r = subprocess.run([sys.executable, str(REPO / "tools" / "inventory_gen.py"), "--check"],
                       capture_output=True, text=True)
    return r.returncode != 0


def reset_suspicion(hosts: list[dict], state: dict) -> dict:
    """KiwiVM 月重置哨兵: 声明了 reset_day 的机器, 若接近重置日且本轮 noaccess/down,
    提示"重置怀疑" —— 重置会换 HostKey/主机名, noaccess(拒连) 是其指纹。返回 {host_id: msg}。"""
    out = {}
    day = time.localtime().tm_mday
    for h in hosts:
        rd = h.get("reset_day")
        if not isinstance(rd, int) or not 1 <= rd <= 31:
            continue
        near = abs(day - rd) <= 2 or (day >= 29 and rd <= 2) or (day <= 2 and rd >= 29)  # 跨月容错
        rec = (state.get("hosts", {}) or {}).get(h["id"], {})
        if near and rec.get("state") in ("noaccess", "down"):
            out[h["id"]] = (f"{h['id']} 失联且临近每月 {rd} 日 KiwiVM 重置日 —— "
                            "重置会换 HostKey/主机名: 先查 KiwiVM 面板确认, 重置过则重种 "
                            "known_hosts(ssh-keygen -R)并核对 ssh config")
    return out


def reset_suspect_findings(hosts: list[dict], state: dict) -> list[dict]:
    """重置哨兵 findings；expected_offline 宿主按 info 呈现（属主已知并接受该离线）。"""
    offline = {str(h.get("id")) for h in hosts if h.get("expected_offline")}
    return [
        {"kind": "reset-suspect", "key": hid,
         "severity": "info" if hid in offline else "warn", "msg": msg}
        for hid, msg in reset_suspicion(hosts, state).items()
    ]


def parse_calendar_rows(text: str) -> tuple[list[dict], list[dict]]:
    """解析人读日历里的两张到期表: 一次性到期行 与 周期事件行。

    只认「## 一次性到期」「## 周期事件」两个小节下的表格行 —— 其它小节的表(如
    「待补全」)不是到期投影, 混进来会误判成漂移。标题列原样取出, 供逐字比对。
    """
    one_time: list[dict] = []
    monthly: list[dict] = []
    section = ""
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("## "):
            section = line[3:].strip()
            continue
        if section not in (CALENDAR_ONCE_SECTION, CALENDAR_PERIODIC_SECTION):
            continue
        if not (line.startswith("|") and line.endswith("|")):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 2:
            continue
        head, title = cells[0], cells[1]
        if _DATE_RE.match(head):
            one_time.append({"date": head, "title": title})
            continue
        m = _MONTHLY_RE.match(head)
        if m:
            monthly.append({"day": int(m.group(1)), "title": title})
    return one_time, monthly


def expiry_calendar_findings(events: list[dict], calendar_text: str) -> list[dict]:
    """纯函数: 比对到期真源(config/expiry.toml)与人读日历投影。

    契约(与 docs/OPERATIONS-CALENDAR.md 头部一致):
      · 真源每条 date 事件, 日历必须有一行, 日期一致且「事项」列 = title 逐字;
      · 真源每条 monthly 事件, 日历必须有一行, 重置日一致且「事项」列 = title 逐字;
      · 反向: 日历里的到期行也必须在真源里有对应事件(抓"真源删了但日历还留着");
      · note 类与 date=UNKNOWN 不进日历(仅记录不告警 / 待补全)。

    为什么要有这道闸: 日历是手抄投影, 2026-12-09 实测它已与真源脱节 —— 真源里
    域名注册(2033-12-28)与实例到期(2027-09-22)早已补全, 日历却仍写 UNKNOWN;
    tencent-light 到期日改了, 日历那一行也不会自己跟着改 ⇒ ⇒ 提醒机制本身在腐。
    """
    one_time, monthly = parse_calendar_rows(calendar_text)
    findings: list[dict] = []
    by_date = {r["date"]: r for r in one_time}
    by_day: dict[int, dict] = {}
    for r in monthly:
        by_day.setdefault(r["day"], r)

    for ev in events:
        if not isinstance(ev, dict):
            continue
        etype = ev.get("type")
        title = str(ev.get("title", "")).strip()
        eid = str(ev.get("id", "")).strip() or "event"
        if etype == "date":
            ds = str(ev.get("date", "")).strip()
            if not _DATE_RE.match(ds):
                continue  # UNKNOWN / 非法日期 ⇒ 待补全, 不进投影
            row = by_date.get(ds)
            if row is None:
                findings.append({"kind": "expiry-calendar", "key": eid, "severity": "warn",
                                 "msg": f"到期真源有 {ds} {title}, 但日历 docs/OPERATIONS-CALENDAR.md 没有这一行"})
            elif row["title"] != title:
                findings.append({"kind": "expiry-calendar", "key": eid, "severity": "warn",
                                 "msg": f"到期事项标题与日历不一致: 真源「{title}」/ 日历「{row['title']}」({ds})"})
        elif etype == "monthly":
            day = ev.get("day")
            if not isinstance(day, int) or isinstance(day, bool):
                continue
            row = by_day.get(day)
            if row is None:
                findings.append({"kind": "expiry-calendar", "key": eid, "severity": "warn",
                                 "msg": f"到期真源有每月 {day} 日 {title}, 但日历 docs/OPERATIONS-CALENDAR.md 没有这一行"})
            elif row["title"] != title:
                findings.append({"kind": "expiry-calendar", "key": eid, "severity": "warn",
                                 "msg": f"周期事项标题与日历不一致: 真源「{title}」/ 日历「{row['title']}」(每月 {day} 日)"})

    src_dates = {str(e.get("date", "")).strip() for e in events
                 if isinstance(e, dict) and e.get("type") == "date"
                 and _DATE_RE.match(str(e.get("date", "")).strip())}
    src_days = {e.get("day") for e in events
                if isinstance(e, dict) and e.get("type") == "monthly"
                and isinstance(e.get("day"), int) and not isinstance(e.get("day"), bool)}
    for r in one_time:
        if r["date"] not in src_dates:
            findings.append({"kind": "expiry-calendar", "key": f"calendar-{r['date']}", "severity": "warn",
                             "msg": f"日历有 {r['date']} {r['title']}, 但到期真源 config/expiry.toml 没有这一条"})
    for r in monthly:
        if r["day"] not in src_days:
            findings.append({"kind": "expiry-calendar", "key": f"calendar-day{r['day']}", "severity": "warn",
                             "msg": f"日历有每月 {r['day']} 日 {r['title']}, 但到期真源 config/expiry.toml 没有这一条"})
    return findings


def expiry_calendar_findings_from_disk() -> list[dict]:
    """从磁盘读真源与投影再对账。读不到 ⇒ 报"读不到", 不报"一致"(读不到 ≠ 没有)。"""
    try:
        events = tomllib.loads(EXPIRY_CONFIG.read_text()).get("event", [])
    except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        return [{"kind": "expiry-calendar", "key": "expiry.toml", "severity": "crit",
                 "msg": f"到期真源读不到或解析失败: {EXPIRY_CONFIG} ({exc.__class__.__name__})"}]
    try:
        calendar_text = CALENDAR_DOC.read_text()
    except OSError as exc:
        return [{"kind": "expiry-calendar", "key": "OPERATIONS-CALENDAR.md", "severity": "crit",
                 "msg": f"人读日历投影读不到: {CALENDAR_DOC} ({exc.__class__.__name__})"}]
    return expiry_calendar_findings(events, calendar_text)


def _hub_branch_bodies(cycle_text: str, hub: str) -> list[list[str]]:
    """产出中枢分支的「then 段」正文(到 else / fi 为止; 支持嵌套 if)。

    只取 then 段 ⇒ ⇒ else 分支(非中枢节点用的 uv 路径)不参与判定 ——
    中枢走的是 then 段, 判错分支等于没判。
    """
    lines = cycle_text.splitlines()
    out: list[list[str]] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if re.match(r"\s*if\b", line) and re.search(r'"\$ME"\s*=\s*' + re.escape(hub), line):
            body: list[str] = []
            depth = 0
            j = i + 1
            while j < len(lines):
                s = lines[j].strip()
                if depth == 0 and (s == "fi" or s.startswith("else")):
                    break
                if re.match(r"if\b", s):
                    depth += 1
                elif s == "fi":
                    depth -= 1
                body.append(lines[j])
                j += 1
            out.append(body)
            i = j
        i += 1
    return out


def collect_launch_findings(cycle_text: str, hub: str = LAB_LAN_HUB) -> list[dict]:
    """纯函数: 核对中枢的 collect 步是否被改回「经 uv 包装启动」。

    契约(2026-12-09 实测根因): launchd 拉起的 `uv run --script` 进程访问实验室网段
    (192.168.77.0/24)会被系统拒绝(connect() ⇒ errno=65 EHOSTUNREACH)⇒ ⇒ 中枢那一轮
    采集把 16 台 lab 机全判 down ⇒ ⇒ 告警面被投影成 16 条 reach 假告警。
    同一台机、同一秒、同一个解释器二进制, 直接执行 ⇒ ⇒ 全部可达 ⇒ ⇒ 变量是**启动路径**
    (uv 包装), 不是解释器身份、不是并发、不是目标机故障。

    ⇒ ⇒ 中枢的 collect 步必须用绝对路径的解释器直接跑, 不能经 uv 包装。
    这条不变量此前只写在 cycle.sh 的一行注释里 ⇒ ⇒ 并发改动顺手拍平时没有任何工具会发现
    ⇒ ⇒ 现在它是机器可判的契约。

    读不到/结构变了 ⇒ 报"读不到", 不报"一致"(读不到 ≠ 没有)。
    """
    findings: list[dict] = []
    bodies = _hub_branch_bodies(cycle_text, hub)
    steps: list[str] = []
    for body in bodies:
        for ln in body:
            s = ln.strip()
            if s.startswith("step collect ") and COLLECT_SCRIPT in s:
                steps.append(s[len("step collect "):].split("||")[0].strip())
    if not steps:
        return [{"kind": "collect-launch", "key": "cycle.sh", "severity": "crit",
                 "msg": (f"cycle.sh 里找不到中枢({hub})的 collect 步 ⇒ ⇒ 采集走哪条路径已不可知 "
                         f"⇒ ⇒ 请人工核对(可能是特例分支被拍平)")}]
    for step in steps:
        if "uv run" in step:
            findings.append({
                "kind": "collect-launch", "key": "cycle.sh", "severity": "crit",
                "msg": (f"中枢 collect 步经 uv 包装启动 ⇒ ⇒ launchd 下访问实验室网段会被系统拒绝"
                        f"(errno=65)⇒ ⇒ 16 台 lab 机整体假 down ⇒ ⇒ 请改用绝对路径的解释器直接跑: {step}"),
            })
        elif not re.search(r"(^|\s)/\S*python", step):
            findings.append({
                "kind": "collect-launch", "key": "cycle.sh", "severity": "crit",
                "msg": f"中枢 collect 步未使用绝对路径的解释器 ⇒ ⇒ 采集路径不可知 ⇒ ⇒ 请人工核对: {step}",
            })
    return findings


def collect_launch_findings_from_disk() -> list[dict]:
    """读 cycle.sh 再核对。读不到 ⇒ 报"读不到", 不报"一致"(读不到 ≠ 没有)。"""
    try:
        text = CYCLE_SCRIPT.read_text()
    except OSError as exc:
        return [{"kind": "collect-launch", "key": "cycle.sh", "severity": "crit",
                 "msg": f"周期脚本读不到: {CYCLE_SCRIPT} ({exc.__class__.__name__})"}]
    return collect_launch_findings(text)


# ───────────────────────── swap 残留判定(2026-12-10) ─────────────────────────
# 事实: macOS 的 `vm.swapusage` used 测的是**已换出页的总量**, 不是当前内存压力 ——
#   没有新压力时那些页不会被换回来, 于是 swap 百分比会长期停在高位。
#   当前压力由 mem_used_pct 表达(macOS 取 memory_pressure 的 "System-wide memory free
#   percentage", Linux 取 MemAvailable)—— 采集面早就有这个指标, 只是 swap 判据没用它。
#
# ⚠ 只判「低紧迫度的残留」, **不判「误报」, 更不抑制**: 2026-12-05 unit-mac-04 内核 panic
#   前, swap 95.4% 而 RAM 只用 38%(swap 余量仅 47MB)—— 高 swap 本身就是真风险
#   (活着的进程的页被换出去了, 机器在颠簸)。所以本检查项只把「这条告警紧迫度低」
#   这件事讲清楚 ⇒ ⇒ 降级/合并键/改文案这类判据改动留给 collect.py 那层由人裁决。
# ⚠ 2026-12-11(台账 §0.87): 判据本体移到 fleetlib.swap_residue_assessment —— 检测侧与
#   判定侧共用同一份实现 ⇒⇒ 两边不可能悄悄分叉(SWAP_RESIDUE_GROUP 也从那里取)。


def _num(value: object) -> float | None:
    """数值化: bool 不算数(它是 int 的子类, 会让 True 变成 1.0)。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _host_metrics(entry: object) -> dict:
    """state.json 的单机条目 → 指标 dict。条目本身就是指标表; 兼容未来包一层 metrics 的形状。"""
    if not isinstance(entry, dict):
        return {}
    inner = entry.get("metrics")
    return inner if isinstance(inner, dict) else entry


def _swap_residue_assess(state: dict, thr: dict, state_err: str | None = None
                         ) -> tuple[list[dict], dict]:
    """内部: (findings, 覆盖率)。判定与覆盖率必须同源 ⇒ ⇒ 不允许各算各的。"""
    findings: list[dict] = []
    coverage = {"hosts_total": 0, "with_swap": 0, "swap_high": 0,
                "judged": 0, "residue": 0, "pressure": 0, "tight": 0,
                "panic_sig": 0, "unknown": 0}

    def add(key: str, msg: str) -> None:
        # severity=info: 这是**元信息**(告警面在讲错一件事), 不是舰队故障 ⇒ ⇒ 不占
        # SwiftBar 的告警位、不产生手机推送(config/routes.toml: info 只进 log)⇒ ⇒
        # 与既有的两条 mbp-5-rex drift 观察项同族。问题消失时照样自动 resolve。
        findings.append({"kind": "swap-residue", "key": key, "severity": "info", "msg": msg})

    if state_err:
        add("state", f"state.json 读不到 ⇒ ⇒ 无法判定 swap 残留: {state_err}")
        return findings, coverage

    cfg = thr.get(SWAP_RESIDUE_GROUP)
    cfg = cfg if isinstance(cfg, dict) else {}
    pressure_pct = _num(cfg.get("pressure_pct"))
    min_headroom = _num(cfg.get("min_headroom_mb"))
    seg_alarm = _num(cfg.get("segments_alarm_pct"))
    comp_alarm = _num(cfg.get("compressed_alarm_pct"))
    if None in (pressure_pct, min_headroom, seg_alarm, comp_alarm):
        add("thresholds", f"thresholds.toml 的 [{SWAP_RESIDUE_GROUP}] 判据不完整"
                          f"(pressure_pct={cfg.get('pressure_pct')!r}, "
                          f"min_headroom_mb={cfg.get('min_headroom_mb')!r}, "
                          f"segments_alarm_pct={cfg.get('segments_alarm_pct')!r}, "
                          f"compressed_alarm_pct={cfg.get('compressed_alarm_pct')!r})"
                          f" ⇒ ⇒ 无法判定 swap 残留")
        return findings, coverage

    swap_grp = thr.get("swap_used_pct")
    swap_grp = swap_grp if isinstance(swap_grp, dict) else {}
    swap_warn = _num(swap_grp.get("warn"))
    if swap_warn is None:
        add("thresholds", "thresholds.toml 缺 [swap_used_pct].warn ⇒ ⇒ 无法判定 swap 残留")
        return findings, coverage

    hosts = state.get("hosts") if isinstance(state, dict) else None
    if not isinstance(hosts, dict):
        add("state", "state.json 里没有 hosts 容器 ⇒ ⇒ 无法判定 swap 残留")
        return findings, coverage
    coverage["hosts_total"] = len(hosts)

    for hid, entry in sorted(hosts.items()):
        m = _host_metrics(entry)
        swap = _num(m.get("swap_used_pct"))
        if swap is None:
            continue
        coverage["with_swap"] += 1
        if swap < swap_warn:
            continue
        coverage["swap_high"] += 1
        mem = _num(m.get("mem_used_pct"))
        free_mb = _num(m.get("swap_free_mb"))
        # ⚠ 判据本体在 fleetlib.swap_residue_assessment(与 collect.py 的告警侧同一份)。
        #   ⚠ 缺项的判定也归它管(mem/swap_free_mb 缺、panic_sig 平台适用但百分比缺)⇒⇒
        #   这里不再另写一份"缺项"规则 ⇒⇒ 两边不可能对同一台机器给出不同结论。
        assess = swap_residue_assessment(m, thr)
        verdict = assess["verdict"]
        if verdict == "unknown":
            coverage["unknown"] += 1
            missing = ",".join(assess["detail"].get("missing_metrics") or []) or "判据读不到"
            add(hid, f"swap_used_pct={swap:g}% (≥ {swap_warn:g}%) 但 {missing} 缺失 "
                     f"⇒ ⇒ 无法判定这一条(读不到 ≠ 没有)")
            continue
        coverage["judged"] += 1
        if verdict == "pressure":
            coverage["pressure"] += 1
            continue                       # 当前有内存压力 ⇒ 不是残留(collect.py 的 swap 告警是对的)
        if verdict == "tight":
            coverage["tight"] += 1
            continue                       # swap 空间真挤 ⇒ 是真风险, 不算残留(见文件头注释)
        if verdict == "panic_sig":
            coverage["panic_sig"] += 1
            detail = assess["detail"]
            add(hid, f"swap_used_pct={swap:g}% (≥ {swap_warn:g}%) 且 compressor 到了 "
                     f"2026-12-05 崩溃现场那个比值(segments {detail.get('compressor_seg_pct'):g}% / "
                     f"compressed pages {detail.get('compressor_pages_pct'):g}%)"
                     f" ⇒ ⇒ 这一条是**真风险**, 不是历史换出残留")
            continue
        coverage["residue"] += 1
        detail = assess["detail"]
        seg = detail.get("compressor_seg_pct")
        comp = detail.get("compressor_pages_pct")
        sig = ""
        if isinstance(seg, (int, float)) and isinstance(comp, (int, float)):
            sig = (f", 且 compressor 离 2026-12-05 崩溃现场还有余量"
                   f"(segments {seg:g}% < {seg_alarm:g}% / compressed pages {comp:g}% < {comp_alarm:g}%)")
        add(hid, f"swap_used_pct={swap:g}% (≥ {swap_warn:g}%) 但当前 mem_used_pct={mem:g}% "
                 f"< {pressure_pct:g}%(没有内存压力), 且 swap 还剩 {free_mb:g} MB 余量 "
                 f"(≥ {min_headroom:g} MB){sig} "
                 f"⇒ ⇒ 这是**历史换出残留**不是当前内存压力 ⇒ ⇒ 本条 swap 告警紧迫度低"
                 f"(不据此抑制 collect.py 的告警)")
    return findings, coverage


def swap_residue_findings(state: dict, thr: dict, state_err: str | None = None) -> list[dict]:
    """纯函数: 判定「swap 高位」是当前内存压力, 还是低紧迫度的历史换出残留。

    契约(2026-12-10 实测):
      · macOS `vm.swapusage` 的 used 是**已换出页的总量**; 没有新压力时这些页不会被换回来,
        于是 used 长期停在高位 ⇒ ⇒ 它测的是「历史上换出过多少」, 不是「现在紧不紧」。
      · 当前压力由 mem_used_pct 表达 —— 采集面早就有, 只是 swap 判据没用它。
      · 「低紧迫度的换出残留」= swap 高位 + 当前 RAM 宽裕 + **swap 还有余量**。
        第三条必需: 已知真阳性(unit-mac-04 崩溃前兆: swap 95.4% / RAM 38% / 余量 47MB)
        会被前两条错判成残留, 被第三条挡住。

    读不到 state / 阈值缺失 ⇒ ⇒ 报「不可判定」, 不报「一致」(读不到 ≠ 没有)。
    """
    return _swap_residue_assess(state, thr, state_err)[0]


def swap_residue_coverage(state: dict, thr: dict, state_err: str | None = None) -> dict:
    """覆盖率: swap 高位的机器里判定了多少台、其中多少台不可判定。

    报部分覆盖的数必须同时报覆盖率 ⇒ ⇒ 这个口径随 findings 一起落到 drift.json,
    避免「只报了 3 台残留」却不说全队有多少台 swap 高位。
    """
    return _swap_residue_assess(state, thr, state_err)[1]


# ───────────────── 采集器拒收(2026-12-10, 台账 §0.36/§0.41) ─────────────────
# 事故: 2026-12-10 清单同步把 7 台 VPS 的 reach 改掉 ⇒ ⇒ 采集器**逐台拒收**它们
#   (observation_result=profile_invalid)⇒ ⇒ 而当时**没有任何检查项**说「这是配置问题」
#   ⇒ ⇒ 域级键反而喊「网段断电/出口故障」⇒ ⇒ 喊错方向 ⇒ ⇒ 现场是靠人盯 up 计数才发现的。
# ⇒ ⇒ 契约: 采集器拒收 ⇒ ⇒ **确定性的本地问题**(清单口径 / 固定观察者的密钥与指纹)
#   ⇒ ⇒ 网络再好也不会自愈 ⇒ ⇒ 不喊就等于永久静默 ⇒ ⇒ 必须 crit。
# ⚠ 只在中枢上查: 只有采集中枢的 state.json 里才有 observation_result。


def observer_refusal_findings(state: dict, state_err: str | None = None) -> list[dict]:
    """采集器拒收的固定观察者机器 ⇒ ⇒ 本地配置/身份校验没过 ⇒ ⇒ 永远不自愈。

    2026-12-10 实测(台账 §0.36): 清单把 7 台 VPS 的 reach 改掉后, 采集器逐台拒收
    (observation_result=profile_invalid)⇒ ⇒ 当时没有任何检查项说「这是配置问题」
    ⇒ ⇒ 域级键反而喊「网段断电/出口故障」⇒ ⇒ 喊错方向 ⇒ ⇒ 这条就是补那个缺口。

    ⚠ 为什么必须是 crit: 拒收是**确定性**的本地问题 ⇒ ⇒ 网络再好也不会自愈
      ⇒ ⇒ 不喊就等于永久静默 ⇒ ⇒ 而它恰恰是「采不到」的最常见成因之一。
    ⚠ 读不到 state.json ⇒ ⇒ 报「不可判定」(warn)⇒ ⇒ 绝不因为读不到就当没有。
    """
    if state_err:
        return [{"kind": "observer-refusal", "key": "state", "severity": "warn",
                 "msg": f"state.json 读不到 ⇒ ⇒ **不可判定**采集器是否拒收: {state_err}"}]
    hosts = state.get("hosts") or {}
    out: list[dict] = []
    for hid, rec in sorted(hosts.items()):
        if not isinstance(rec, dict):
            continue
        if rec.get("observation_result") != "profile_invalid":
            continue
        detail = str(rec.get("reason") or "").strip()
        out.append({"kind": "observer-refusal", "key": hid, "severity": "crit",
                    "msg": f"{hid} 的固定观察者路径**被采集器拒收** ⇒ ⇒ 本地配置/身份校验没过"
                           f"(清单口径, 或固定观察者的密钥/指纹)⇒ ⇒ 网络再好也不会自愈"
                           f"⇒ ⇒ 这台机器必然采不到" + (f": {detail}" if detail else "")})
    return out


def _read_state() -> tuple[dict, str | None]:
    """读中枢 state.json。返回 (内容, 错误描述)。读不到 ⇒ ⇒ 内容为空且错误描述非空。"""
    try:
        return json.loads((state_dir() / "state.json").read_text()), None
    except (OSError, ValueError) as exc:
        return {}, f"{exc.__class__.__name__}: {exc}"


def _read_thresholds() -> tuple[dict, str | None]:
    """读阈值真源。返回 (内容, 错误描述)。"""
    try:
        return load_toml(CONFIG / "thresholds.toml"), None
    except (OSError, ValueError) as exc:
        return {}, f"{exc.__class__.__name__}: {exc}"


# ───────────────── 中枢观测作业归属(2026-12-10, 台账 §0.37) ─────────────────
# 事故: 2026-12-09 中枢从 LaunchAgent 改 cron 驱动时, 只搬了采集/同步/看门狗六项
#   ⇒ ⇒ 8 个 com.fleetops.* 观测作业既不在 cron 也没被加载 ⇒ ⇒ 全部静默死亡
#   ⇒ ⇒ 而且「没产出」不产生告警 ⇒ ⇒ 盲区自己不会喊。
# ⇒ ⇒ 契约: 中枢上装着的**每一个** com.fleetops.* 作业, 要么在作业表里(有归属),
#   要么在豁免表里(带理由)⇒ ⇒ 漏项由本检查项当场喊出来。
OBS_JOBS_SCRIPT = REPO / "hosts" / "unit-mac-03" / "bin" / "ensure-observation-jobs.sh"
OBS_JOBS_AGENT_DIR = Path.home() / "Library" / "LaunchAgents"


def parse_obs_jobs_manifest(text: str) -> tuple[dict[str, dict], dict[str, str]]:
    """纯函数: 解析作业清单脚本里的 JOBS / EXCLUDED 两张表。

    返回 (作业表 {label: {kind,match,command,stdout,stderr,needs_proxy}}, 豁免表 {label: 理由})。
    读不到 / 解析不出来 ⇒ ⇒ 返回空表 ⇒ ⇒ 调用方按「不可判定」处理(不报「一致」)。
    """
    jobs: dict[str, dict] = {}
    excluded: dict[str, str] = {}

    def _table(name: str) -> list[str]:
        m = re.search(r"^" + re.escape(name) + r"='(.*?)'\s*$", text, re.S | re.M)
        if not m:
            return []
        return [ln for ln in m.group(1).splitlines() if ln.strip()]

    for line in _table("JOBS"):
        f = line.split("|")
        if len(f) != 7 or not f[0].strip():
            continue
        jobs[f[0].strip()] = {
            "kind": f[1].strip(),
            "match": f[2].strip(),
            "command": f[3].strip(),
            "stdout": f[4].strip(),
            "stderr": f[5].strip(),
            "needs_proxy": f[6].strip(),
        }
    for line in _table("EXCLUDED"):
        f = line.split("|", 1)
        if len(f) != 2 or not f[0].strip():
            continue
        excluded[f[0].strip()] = f[1].strip()
    return jobs, excluded


def obs_jobs_findings(installed: list[str], jobs: dict, excluded: dict,
                      manifest_err: str | None = None) -> list[dict]:
    """纯函数: 中枢上装着的观测作业是否都有归属。

    ⚠ 读不到作业清单 ⇒ ⇒ 报「不可判定」, 不报「一致」(读不到 ≠ 没有)。
    """
    findings: list[dict] = []
    if manifest_err:
        findings.append({"kind": "obs-jobs", "key": "manifest", "severity": "crit",
                         "msg": f"作业清单读不到: {manifest_err} ⇒ ⇒ 无法核对中枢观测作业归属"})
        return findings
    known = set(jobs) | set(excluded)
    for label in sorted(set(installed)):
        if label in jobs:
            continue
        if label in excluded:
            if not excluded[label].strip():
                findings.append({"kind": "obs-jobs", "key": label, "severity": "warn",
                                 "msg": f"{label} 在豁免表里但**没写理由** ⇒ ⇒ 请补理由"})
            continue
        findings.append({"kind": "obs-jobs", "key": label, "severity": "crit",
                         "msg": (f"中枢装着 {label} 但它既不在作业表也不在豁免表 ⇒ ⇒ "
                                 f"没人管它 ⇒ ⇒ 请归入 {OBS_JOBS_SCRIPT.name} 的作业表(有归属)"
                                 f"或豁免表(带理由)")})
    return findings


def cron_entries_findings(crontab_text: str, jobs: dict, excluded: dict,
                           manifest_err: str | None = None) -> list[dict]:
    """中枢 crontab 里的作业条目也要有归属, 而且引用的脚本必须真的存在。

    ⚠ 为什么**必须**查 cron(台账 §0.43): §0.37 那次事故**就是一次 cron 迁移**
      ⇒ ⇒ 而 obs-jobs 检查项原本只核对 **launchd 的 plist** ⇒ ⇒ cron 里漏掉或
      引错的条目**它看不见** ⇒ ⇒ 同一个坑还能再踩一次。
    ⇒ ⇒ 两个方向:
      ① crontab 里出现的每个 `com.fleetops.*` label ⇒ ⇒ 必须能在作业表或豁免表里
        找到 ⇒ ⇒ 否则就是「没人管它」(crit)。
      ② crontab 里引用的**仓内脚本路径** ⇒ ⇒ 该文件必须真的存在 ⇒ ⇒ 不存在就是
        「这条 cron 每次都失败 ⇒ ⇒ 静默无效」(crit)。

    ⚠ 读不到 crontab ⇒ ⇒ 报「不可判定」, 不报「一致」(读不到 ≠ 没有)。
    """
    findings: list[dict] = []
    if manifest_err:
        findings.append({"kind": "cron-entries", "key": "manifest", "severity": "crit",
                         "msg": f"作业清单读不到: {manifest_err} ⇒ ⇒ 无法核对 cron 条目的归属"})
        return findings
    known = set(jobs) | set(excluded)
    repo_root = REPO.resolve()
    for line in crontab_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("@"):
            continue
        tokens = stripped.split()
        for label in sorted(set(re.findall(r"com\.fleetops\.[A-Za-z0-9._-]+", stripped))):
            if label in known:
                continue
            findings.append({"kind": "cron-entries", "key": label, "severity": "crit",
                             "msg": (f"crontab 里引用了 {label}, 但它既不在作业表也不在豁免表 "
                                     f"⇒ ⇒ 没人管它 ⇒ ⇒ 请归入 {OBS_JOBS_SCRIPT.name} 的"
                                     f"作业表(有归属)或豁免表(带理由)")})
        for token in tokens:
            if not token.endswith((".sh", ".py")):
                continue
            candidate = Path(token.replace("~", str(Path.home()), 1)) if token.startswith("~") else Path(token)
            try:
                resolved = candidate.resolve()
            except OSError:
                continue
            if not resolved.is_relative_to(repo_root):
                continue
            if resolved.exists():
                continue
            findings.append({"kind": "cron-entries", "key": str(resolved), "severity": "crit",
                             "msg": (f"crontab 引用了仓内脚本 {resolved}, 但**该文件不存在** "
                                     f"⇒ ⇒ 这条 cron 每次都失败 ⇒ ⇒ 静默无效(看着在跑, 其实没跑)")})
    return findings


def crontab_text() -> tuple[str, str | None]:
    """读本机 crontab。返回 (内容, 错误描述)。"""
    try:
        out = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        return "", f"{exc.__class__.__name__}: {exc}"
    if out.returncode != 0:
        # crontab -l 在「没有 crontab」时返回非 0, stderr 形如 "no crontab for user"
        return "", out.stderr.strip() or f"crontab -l rc={out.returncode}"
    return out.stdout, None


def obs_jobs_manifest_from_disk() -> tuple[dict[str, dict], dict[str, str], str | None]:
    """读作业清单脚本, 解析出 JOBS / EXCLUDED 两张表。返回 (作业表, 豁免表, 错误描述)。"""
    try:
        text = OBS_JOBS_SCRIPT.read_text()
    except OSError as exc:
        return {}, {}, f"{exc.__class__.__name__}: {exc}"
    jobs, excluded = parse_obs_jobs_manifest(text)
    if not jobs and not excluded:
        return {}, {}, "作业清单解析不出 JOBS/EXCLUDED 两张表"
    return jobs, excluded, None


def cron_entries_findings_from_disk() -> list[dict]:
    """核对中枢 crontab 里的作业条目(归属 + 引用的仓内脚本是否存在)。"""
    jobs, excluded, manifest_err = obs_jobs_manifest_from_disk()
    text, err = crontab_text()
    if err and not text:
        # 读不到 crontab ⇒ ⇒ 不可判定 ⇒ ⇒ 合并成一条(不静默)
        return [{"kind": "cron-entries", "key": "crontab", "severity": "warn",
                 "msg": f"crontab 读不到 ⇒ ⇒ 无法核对 cron 条目的归属: {err}"}]
    return cron_entries_findings(text, jobs, excluded, manifest_err)


def hub_crontab_findings(crontab_text: str, entries: list[dict]) -> list[dict]:
    """中枢 crontab ↔ config/hub-crontab.toml 的**双向**对账(§0.54)。

    ⚠ 为什么是**双向**(实测): 中枢 crontab 曾有 13 条条目, 仓里只有 3 条有主人
      ⇒ ⇒ 另外 4 条**完全没人管** ⇒ ⇒ 条目被删/被改/换盘重装时没有任何东西会喊
      ⇒ ⇒ 与 §0.37「8 个观测作业静默死亡」同形。
    ⇒ ⇒ 只报「声明了但实机没有」是不够的 ⇒ ⇒ 「实机在跑但仓里没主人」也必须报。

    ⚠ 判据逻辑住在 tools/hub_crontab.py ⇒ ⇒ 这里**只取用**它(SSOT), 不另写一套。
    """
    findings: list[dict] = []
    d = _hub_crontab.diff(entries, crontab_text)
    for m in d["missing"]:
        findings.append({
            "kind": "hub-crontab", "key": f"missing:{m['name']}", "severity": "crit",
            "msg": (f"清单声明的 cron 条目 {m['name']} 在实机不见了 ⇒ ⇒ 这条作业已经死了 "
                    f"(§0.37 同族: 没产出 ⇒ 不产生告警)⇒ ⇒ 装回去: "
                    f"python3 -B tools/hub_crontab.py --install")})
    for m in d["mismatched"]:
        findings.append({
            "kind": "hub-crontab", "key": f"mismatched:{m['name']}", "severity": "warn",
            "msg": (f"cron 条目 {m['name']} 的调度/重定向与清单不符 ⇒ ⇒ 实机 {m['live']} "
                    f"⇒ ⇒ 声明 {m['expected']}")})
    for m in d["duplicated"]:
        findings.append({
            "kind": "hub-crontab", "key": f"duplicated:{m['name']}", "severity": "warn",
            "msg": (f"cron 条目 {m['name']} 在实机出现了 {m['count']} 次 ⇒ ⇒ 它会**跑两遍** "
                    f"⇒ ⇒ 装回去可收敛回一条")})
    for m in d["undeclared"]:
        findings.append({
            "kind": "hub-crontab", "key": f"undeclared:{m.get('body') or m['line']}",
            "severity": "warn",
            "msg": (f"实机 crontab 里有仓里没主人的条目 ⇒ ⇒ {m['line']} ⇒ ⇒ "
                    f"请登记进 config/hub-crontab.toml")})
    return findings


def hub_crontab_findings_from_disk() -> list[dict]:
    """从中枢的 crontab 与仓里的清单对账(只在中枢上有意义)。"""
    if _hub_crontab is None:
        return [{"kind": "hub-crontab", "key": "module", "severity": "warn",
                 "msg": (f"hub_crontab 模块导入失败 ⇒ ⇒ 无法对账中枢 crontab 与清单: "
                         f"{_HUB_CRONTAB_IMPORT_ERROR}")}]
    try:
        entries = _hub_crontab.load_entries()
    except ValueError as exc:
        return [{"kind": "hub-crontab", "key": "manifest", "severity": "warn",
                 "msg": f"中枢 crontab 清单读不到 ⇒ ⇒ 无法对账: {exc}"}]
    text, err = crontab_text()
    if err and not text:
        # 读不到 crontab ⇒ ⇒ 不可判定 ⇒ ⇒ 绝不报「一致」(读不到 ≠ 没有)
        return [{"kind": "hub-crontab", "key": "crontab", "severity": "warn",
                 "msg": f"crontab 读不到 ⇒ ⇒ 无法对账中枢 crontab 与清单: {err}"}]
    return hub_crontab_findings(text, entries)


def obs_jobs_findings_from_disk() -> list[dict]:
    """中枢上核对作业归属。只在中枢上有意义(作业装在那台机器上)。"""
    try:
        text = OBS_JOBS_SCRIPT.read_text()
    except OSError as exc:
        return obs_jobs_findings([], {}, {}, f"{exc.__class__.__name__}: {exc}")
    jobs, excluded = parse_obs_jobs_manifest(text)
    if not jobs and not excluded:
        return obs_jobs_findings([], {}, {}, "作业清单解析不出 JOBS/EXCLUDED 两张表")
    try:
        installed = sorted(p.stem for p in OBS_JOBS_AGENT_DIR.glob("com.fleetops.*.plist")
                           if ".bak-" not in p.name)
    except OSError as exc:
        return obs_jobs_findings([], jobs, excluded, f"作业目录读不到: {exc}")
    return obs_jobs_findings(installed, jobs, excluded)


def station_gateway_findings(artifact: dict | None, artifact_err: str | None,
                              samples: list[dict] | None, samples_err: str | None,
                              confirm: int = 2, *, samples_warn: bool = True) -> tuple[list[dict], dict]:
    """第三层: 「站网关不可达」(§0.31 / §0.49)。

    ⚠ 这条检查项的**唯一开关**是「判据裁定凭据」(由 station_gateway_criterion.py --decide
      产出)⇒ ⇒ 凭据**自带证据**(≥24h 窗口 / ≥24 样本 / 演练 proven 且覆盖所选口径)
      ⇒ ⇒ 这里**逐条复核**证据 ⇒ ⇒ 没有真证据就开不了告警 ⇒ ⇒ fail-closed。
    ⚠ 「凭据不存在」= 判据**尚未裁定**(有意为之)⇒ ⇒ **不报 finding**, 只在报告里说明
      ⇒ ⇒ 免得每天多一条噪声; 但报告里会写明「站网关状态**未纳入**告警面」。
    ⚠ 读不到 ≠ 没有: 凭据在但读不出来 / 证据不足 ⇒ ⇒ warn(明确说「没纳入告警面」);
      凭据有效但样本读不到 ⇒ ⇒ warn(说「判不了」, 绝不报「可达」)。
    ⚠ samples_warn=False ⇒ ⇒ 「样本读不到」**不在这条报** ⇒ ⇒ 留给观测器那条统一报
      ⇒ ⇒ 一个根因只出一声(§0.52)。
    """
    findings: list[dict] = []
    # ⚠ 「是否纳入告警面」是**独立字段** ⇒ ⇒ 不要把它塞进 why 里 ⇒ ⇒
    #   否则人读输出里会出现「未纳入告警面」重复两遍(改过一次, 记在这里)。
    report: dict = {"state": "undecided", "criterion": None, "why": "",
                    "in_alert_surface": False,
                    "alert_surface_note": "「站网关不可达」**未纳入**告警面"}

    if artifact_err:
        report.update({"state": "credential-unreadable", "why": artifact_err})
        findings.append({"kind": "station-gateway", "key": "credential", "severity": "warn",
                         "msg": f"站网关判据凭据读不出来 ⇒ ⇒ 第三层告警**未纳入**告警面: {artifact_err}"})
        return findings, report
    if artifact is None:
        report.update({"state": "undecided",
                       "why": "判据尚未裁定(有意为之, §0.31/§0.49)"})
        return findings, report

    ok, why = validate_decision(artifact)
    if not ok:
        report.update({"state": "unproven", "criterion": artifact.get("criterion"), "why": why})
        findings.append({"kind": "station-gateway", "key": "credential", "severity": "warn",
                         "msg": (f"站网关判据凭据**证据不足** ⇒ ⇒ 第三层告警**未纳入**告警面: {why}"
                                 f" ⇒ ⇒ 修好凭据(≥24h 窗口 + 演练 proven)后自动生效")})
        return findings, report

    criteria = list(artifact.get("criteria") or [])
    report.update({"state": "decided", "criterion": artifact.get("criterion"),
                   "label": artifact.get("label"), "criteria": criteria,
                   "decided_at": artifact.get("decided_at"),
                   "in_alert_surface": True,
                   "alert_surface_note": (f"「站网关不可达」**已纳入**告警面"
                                          f"(判据: {artifact.get('label') or criteria})")})
    if samples_err:
        report.update({"state": "undeterminable", "why": samples_err})
        if samples_warn:
            findings.append({"kind": "station-gateway", "key": "samples", "severity": "warn",
                             "msg": f"站网关样本读不到 ⇒ ⇒ 判不了站网关是否不可达: {samples_err}"})
        return findings, report

    verdict = evaluate_criterion_state(samples or [], criteria, confirm)
    report.update({"state": verdict["state"], "why": verdict.get("why"),
                   "last_sample": verdict.get("last")})
    if verdict["state"] == "unreachable":
        findings.append({"kind": "station-gateway", "key": "gateway", "severity": "crit",
                         "msg": (f"站网关不可达(判据: {artifact.get('label') or criteria} ⇒ ⇒ "
                                 f"{verdict.get('why')}) ⇒ ⇒ 整站失联的根因候选 ⇒ ⇒ "
                                 f"先查网关/交换机, 别先怀疑站里的机器")})
    elif verdict["state"] == "undeterminable":
        findings.append({"kind": "station-gateway", "key": "gateway", "severity": "warn",
                         "msg": (f"站网关状态**判不了** ⇒ ⇒ 不能说它可达(读不到 ≠ 正常): "
                                 f"{verdict.get('why')}")})
    return findings, report


def station_gateway_observer_findings(samples: list[dict] | None, max_age_min: int,
                                      now: datetime | None = None,
                                      samples_err: str | None = None,
                                      armed: bool = False) -> tuple[list[dict], dict]:
    """第三层的**数据源**还活着吗?(台账 §0.52)

    ⚠ 为什么要有这条(§0.37 的同族教训): 观测器是 24h 窗口的**唯一数据源** ⇒ ⇒
      它一停, 窗口就永远填不满 ⇒ ⇒ 判据永远定不出来 ⇒ ⇒ 第三层永远上不了告警面
      ⇒ ⇒ 而「没产出」**不产生任何告警**⇒ ⇒ 盲区自己不会喊。
      ⇒ ⇒ 所以这里查的是「最近还有没有新样本」⇒ ⇒ 停了就会喊, 不靠人记得。
    ⚠ 读不到 ≠ 没有: 样本读不出来 / 时间戳解析不了 ⇒ ⇒ warn(说判不了), **绝不**说它活着。
    ⚠ armed(凭据有效 ⇒ ⇒ 第三层**已在**告警面): 这时数据源死了 = **告警面瞎了**
      ⇒ ⇒ 升级成 crit ⇒ ⇒ 噪声与暴露面成正比(还没装上时只是 warn)。
    """
    report: dict = {"state": "unknown", "samples": 0, "last_sample": None, "age_min": None,
                    "armed": armed}
    sev = "crit" if armed else "warn"
    extra = ("⇒ ⇒ 第三层**已在**告警面, 现在数据源死了 ⇒ ⇒ 告警面**瞎了**"
             if armed else "⇒ ⇒ 第三层还没上告警面(判据未裁定)")
    if samples_err:
        report.update({"state": "unreadable", "why": samples_err})
        return [{"kind": "station-gateway", "key": "observer", "severity": sev,
                 "msg": (f"站网关样本读不到 ⇒ ⇒ 判不了观测器是否还活着, 也判不了站网关是否不可达: "
                         f"{samples_err} ⇒ ⇒ 24h 窗口可能永远填不满 {extra}")}], report
    rows = samples or []
    report["samples"] = len(rows)
    if not rows:
        report.update({"state": "no-samples"})
        return [{"kind": "station-gateway", "key": "observer", "severity": sev,
                 "msg": ("站网关观测器**一个样本都没产出** ⇒ ⇒ 24h 窗口永远填不满 "
                         f"⇒ ⇒ 第三层的判据永远定不出来 ⇒ ⇒ 查 cron 条目与脚本 {extra}")}], report
    last_ts = rows[-1].get("ts")
    report["last_sample"] = last_ts
    parsed = parse_sample_ts(last_ts)
    if parsed is None:
        report.update({"state": "undeterminable", "why": f"最后一条样本的 ts 解析不了: {last_ts!r}"})
        return [{"kind": "station-gateway", "key": "observer", "severity": sev,
                 "msg": ("站网关最后一条样本的时间戳解析不了 ⇒ ⇒ 判不了观测器是否还活着 "
                         f"⇒ ⇒ 绝不据此说它活着: {last_ts!r} {extra}")}], report
    now = now or datetime.now(timezone.utc)
    age_min = round((now - parsed).total_seconds() / 60, 1)
    report["age_min"] = age_min
    if age_min < 0:
        # ⚠ 负数年龄 = 样本时间戳在**未来** ⇒ ⇒ 要么机器时钟错了, 要么这份读数不可信
        #   ⇒ ⇒ 不能据此说它活着(与「读不到 ≠ 正常」同一条纪律: 不可信 ⇒ 不可判)。
        report.update({"state": "undeterminable", "why": f"最后一条样本的时间戳在未来({age_min} 分钟)"})
        return [{"kind": "station-gateway", "key": "observer", "severity": sev,
                 "msg": (f"站网关最后一条样本的时间戳在**未来**({age_min} 分钟) ⇒ ⇒ 读数不可信"
                         f" ⇒ ⇒ 判不了观测器是否还活着 ⇒ ⇒ 绝不据此说它活着 {extra}")}], report
    if age_min > max_age_min:
        report.update({"state": "stale"})
        return [{"kind": "station-gateway", "key": "observer", "severity": sev,
                 "msg": (f"站网关观测器**{age_min} 分钟没有新样本**(阈值 {max_age_min} 分钟)"
                         f" ⇒ ⇒ 24h 窗口永远填不满 ⇒ ⇒ 第三层的判据永远定不出来"
                         f" ⇒ ⇒ 查 cron 条目与脚本 {extra}")}], report
    report.update({"state": "alive"})
    return [], report


def station_gateway_from_disk(confirm: int = 2, max_age_min: int | None = 15,
                              now: datetime | None = None) -> tuple[list[dict], dict]:
    """从状态目录读判据凭据与样本, 跑第三层检查。

    ⚠ 样本**总是**读(哪怕凭据还没裁定)⇒ ⇒ 因为「观测器还活着吗」与「判据裁没裁」
      **无关**⇒ ⇒ 数据源死了必须有人喊(§0.52 的教训: §0.37 那次「没产出 ⇒ ⇒
      不产生告警 ⇒ ⇒ 盲区自己不会喊」)。
    ⚠ max_age_min 读不到/不合法 ⇒ ⇒ **不判**观测器死活(不能确认就不判)⇒ ⇒ warn 一次。
    """
    d = state_dir()
    artifact_path = d / DECISION_FILE
    artifact: dict | None = None
    artifact_err: str | None = None
    if artifact_path.exists():
        try:
            loaded = json.loads(artifact_path.read_text(encoding="utf-8"))
            artifact = loaded if isinstance(loaded, dict) else None
            if artifact is None:
                artifact_err = "凭据不是 JSON 对象"
        except (OSError, ValueError) as exc:
            artifact_err = f"{exc.__class__.__name__}: {exc}"
    samples: list[dict] = []
    samples_err: str | None = None
    sample_path = d / "station-gateway.jsonl"
    if not sample_path.exists():
        # ⚠ 文件**不存在** ≠ 读不出来 ⇒ ⇒ 它就是「一个样本都没产出」⇒ ⇒ 交给观测器那条
        #   按「no-samples」说(更可行动: 查 cron 条目与脚本)⇒ ⇒ 别混成「读不出来」。
        samples = []
    else:
        try:
            for line in sample_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    samples.append(row)
        except OSError as exc:
            samples_err = f"{exc.__class__.__name__}: {exc}"

    findings: list[dict] = []
    # ⚠ 先判凭据(要知道第三层**是不是已经在告警面上**)⇒ ⇒ 再判数据源
    #   ⇒ ⇒ 数据源死了时, 已在告警面 ⇒ ⇒ crit(告警面瞎了); 还没上 ⇒ ⇒ warn。
    cred_findings, report = station_gateway_findings(
        artifact, artifact_err, samples, samples_err, confirm, samples_warn=False)
    armed = report.get("in_alert_surface") is True
    if not isinstance(max_age_min, int) or max_age_min < 1:
        # 阈值读不到 ⇒ ⇒ 判不了观测器是否还活着 ⇒ ⇒ 不能确认就不判(不能拿默认值蒙过去)
        obs_report = {"state": "no-threshold", "armed": armed,
                      "why": "thresholds.toml 缺 [station_gateway].max_sample_age_min"}
        findings.append({"kind": "station-gateway", "key": "threshold", "severity": "warn",
                         "msg": "thresholds.toml 的 [station_gateway].max_sample_age_min 读不到 "
                                "⇒ ⇒ 判不了站网关观测器是否还活着(不能确认就不判)"})
    else:
        obs_findings, obs_report = station_gateway_observer_findings(
            samples, max_age_min, now=now, samples_err=samples_err, armed=armed)
        findings += obs_findings

    # ⚠ 「样本读不到」由**观测器那条**统一报(它说得更全: 既判不了观测器, 也判不了站网关)
    #   ⇒ ⇒ 这里不让凭据那条重复报 ⇒ ⇒ 一个根因只出一声。
    report["observer"] = obs_report
    return findings + cred_findings, report


def repo_sync_findings(state_doc: dict | None, now: float, *,
                       max_fetch_age_sec: int = 86400,
                       max_run_age_sec: int = 5400) -> list[dict]:
    """中枢全仓同步器健康判据（纯函数）。

    只报「同步器没在跑 / 状态回执断更 / 拉取远端长期失败」；
    `blocked` + `in-flight local changes protected`（G3 保护本地在途改动）不视为调度故障，不推送告警。
    """
    if not isinstance(state_doc, dict):
        return [{"kind": "repo-sync", "key": "status-file", "severity": "warn",
                 "msg": "中枢仓同步状态文件 state.json 缺失或不可读 ⇒ ⇒ sync-fleet-repo 未运行或无产出"}]
    findings: list[dict] = []
    lfo = state_doc.get("last_fetch_ok")
    if not isinstance(lfo, (int, float)) or lfo <= 0:
        findings.append({"kind": "repo-sync", "key": "fetch-stale", "severity": "warn",
                         "msg": "中枢仓同步 state.json 缺有效 last_fetch_ok ⇒ ⇒ 无法确认最近成功拉取时间"})
    else:
        fetch_age = now - float(lfo)
        if fetch_age > max_fetch_age_sec:
            findings.append({"kind": "repo-sync", "key": "fetch-stale", "severity": "warn",
                             "msg": (f"中枢仓同步距上次成功 git fetch 已 {int(fetch_age)}s（阈值 {max_fetch_age_sec}s）⇒ ⇒ "
                                     "远端持续不可达或同步未执行")})
    ts = state_doc.get("ts")
    if isinstance(ts, (int, float)) and ts > 0:
        run_age = now - float(ts)
        if run_age > max_run_age_sec:
            findings.append({"kind": "repo-sync", "key": "status-stale", "severity": "warn",
                             "msg": (f"距上次 sync-fleet-repo 运行状态回执已 {int(run_age)}s（阈值 {max_run_age_sec}s）⇒ ⇒ "
                                     "周期同步作业可能停摆或 cron 条目丢失")})
    return findings


def repo_sync_findings_from_disk(now: float | None = None) -> list[dict]:
    try:
        doc = json.loads((state_dir() / "repo-sync" / "state.json").read_text())
    except (OSError, ValueError):
        doc = None
    return repo_sync_findings(doc, time.time() if now is None else now)


def run(*, notify_on: bool = False) -> dict:
    hosts = load_inventory()
    ts = tailscale_json()
    peers = None
    findings: list[dict] = []
    if ts is None:
        findings.append({"kind": "tailscale-unavailable", "key": "cli", "severity": "info",
                         "msg": "本机无法读取 tailscale status,跳过 tailnet 对账"})
    else:
        peers = list(ts.get("Peer", {}).values())
        if ts.get("Self"):
            peers.append(dict(ts["Self"], Online=True))  # 本机不在 Peer 里,但也是 tailnet 节点
        findings += compare(peers, hosts)
    if generated_stale():
        findings.append({"kind": "generated", "key": "generated", "severity": "warn",
                         "msg": "generated/ 与清单不一致,请运行 make gen 并提交"})
    findings += expiry_calendar_findings_from_disk()
    is_hub = is_collector()
    if is_hub:
        findings += known_hosts_gaps(hosts, local_id=local_host_id())
        # 中枢专属: 采集步若被改回 uv 包装 ⇒ ⇒ 16 台 lab 机整体假 down ⇒ ⇒ 提前发现,
        # 不等 5 分钟后的告警面被 16 条 reach 假告警淹没才发现。
        findings += collect_launch_findings_from_disk()
        # 中枢专属: 装着的每个 com.fleetops.* 观测作业都要有归属(§0.37 的漏项契约)
        findings += obs_jobs_findings_from_disk()
        # 中枢专属: crontab 里的条目也要有归属, 且引用的仓内脚本必须存在(§0.43)
        #   ⇒ ⇒ §0.37 那次事故就是 cron 迁移 ⇒ ⇒ 只查 launchd plist 抓不到同一类坑
        findings += cron_entries_findings_from_disk()
        # 中枢专属: crontab ↔ 声明清单的**双向**对账(§0.54)
        #   ⇒ ⇒ 声明了却没了 = 那条作业死了(crit); 实机在跑却没主人 = 没人管它(warn)
        findings += hub_crontab_findings_from_disk()
        # 中枢专属: 全仓同步器状态回执新鲜度与最近成功 fetch 新鲜度
        #   ⇒ ⇒ 防「sync-fleet-repo 无调度或长期不可达却静默 exit 0」的 13 天停摆复发
        findings += repo_sync_findings_from_disk()
    # KiwiVM 重置哨兵(bwg2 类月重置机的"卡住"自动分诊)
    state, state_err = _read_state()
    findings += reset_suspect_findings(hosts, state)
    # swap 残留判定(2026-12-10): swap 占用高位 ≠ 当前内存压力 ⇒ ⇒ 只报警不抑制。
    # 只有中枢的 state.json 里有全队指标 ⇒ ⇒ 这条只在中枢上查(同 collect-launch)。
    swap_cov: dict = {}
    station_gateway: dict = {}
    if is_hub:
        thr, thr_err = _read_thresholds()
        if thr_err:
            findings.append({"kind": "swap-residue", "key": "thresholds", "severity": "warn",
                             "msg": f"thresholds.toml 读不到 ⇒ ⇒ 无法判定 swap 残留: {thr_err}"})
        else:
            swap_findings, swap_cov = _swap_residue_assess(state, thr, state_err)
            findings += swap_findings
        # 中枢专属: 采集器拒收的固定观察者机器 ⇒ ⇒ 本地配置问题, 永不自愈(§0.41)
        findings += observer_refusal_findings(state, state_err)
        # 第三层: 「站网关不可达」(§0.31/§0.49)⇒ ⇒ **判据裁定凭据存在且证据齐全**
        #   才纳入告警面 ⇒ ⇒ 阈值也读不到就不喊(不能确认就不喊)⇒ ⇒ fail-closed。
        #   ⚠ 复用上面那一次 thresholds 读取 ⇒ ⇒ 免得同一份文件读两遍、两遍结论不一致。
        sg_group = thr.get("station_gateway") or {}
        sg_confirm = sg_group.get("confirm")
        sg_max_age = sg_group.get("max_sample_age_min")
        if thr_err or not isinstance(sg_confirm, int) or sg_confirm < 1:
            station_gateway = {"state": "no-threshold", "in_alert_surface": False,
                               "alert_surface_note": "「站网关不可达」**未纳入**告警面",
                               "why": thr_err or "thresholds.toml 缺 [station_gateway].confirm"}
            findings.append({"kind": "station-gateway", "key": "threshold", "severity": "warn",
                             "msg": "thresholds.toml 的 [station_gateway].confirm 读不到 ⇒ ⇒ "
                                    "「站网关不可达」**未纳入**告警面(不能确认就不喊)"})
        else:
            sg_findings, station_gateway = station_gateway_from_disk(sg_confirm, sg_max_age)
            findings += sg_findings
    out = {"ts": time.time(), "findings": findings,
           "tailnet_names": tailnet_name_readings(peers, hosts),
           "swap_residue": swap_cov,
           "station_gateway": station_gateway}

    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    prev_path = d / "drift.json"
    try:
        prev_doc = json.loads(prev_path.read_text())
    except (OSError, ValueError):
        prev_doc = {}
    prev = {(f["kind"], f["key"]) for f in prev_doc.get("findings", [])}
    # ⚠⚠⚥ 已**通知到告警面**的 finding 集合(单独记, 不靠 findings 推断)
    #   为什么必须单独记: 「问题消失 ⇒ ⇒ 发 resolve」的集合原先取自**上一版 drift.json 的
    #   findings** ⇒⇒ 而**不带 --notify 的只读跑也会覆写 drift.json** ⇒⇒ finding 在两次
    #   通知之间消失时, 它的键就被只读跑抹掉了 ⇒⇒ 下一轮 --notify 永远等不到它
    #   ⇒⇒ **告警永远不 resolved**(实测: 两条 hub-crontab undeclared 成了孤儿, firing 赖着不走)
    #   ⇒⇒ 所以这里把「已通知集合」单独持久化, 只读跑**原样带过去**。
    prev_notified = {(str(k[0]), str(k[1])) for k in prev_doc.get("notified", []) if len(k) == 2}
    now_set = {(f["kind"], f["key"]) for f in findings}
    # ⇒⇒ 只读跑不动告警面 ⇒⇒ 「已通知集合」原样带过去(不许缩)
    out["notified"] = sorted([list(t) for t in (now_set if notify_on else prev_notified)])
    tmp = d / "drift.tmp"
    tmp.write_text(json.dumps(out, ensure_ascii=False, indent=2))
    tmp.replace(prev_path)
    if notify_on:
        for f in findings:
            notify.send("fleet", f"drift-{f['kind']}-{f['key']}", f["severity"], f["msg"])
        # ⇒⇒ 解除集合 = 「上一版 findings」∪「已通知集合」- 「这一版的 findings」
        #   ⇒⇒ 两个来源都取 ⇒⇒ 只读跑抹掉的键也照样等得到 resolve
        for kind, key in (prev | prev_notified) - now_set:  # 问题消失 → 恢复
            notify.resolve("fleet", f"drift-{kind}-{key}")
    return out


def render_lines(out: dict) -> list[str]:
    """把一次巡检结果渲染成**人读**的几行(纯函数 ⇒ ⇒ 可单测)。

    ⚠ 第三层「未纳入告警面」必须出现在这里 ⇒ ⇒ 免得「没有 finding」被误读成
      「站网关正常」(读不到 ≠ 没有, 同 §0.31 的口径)。
    """
    lines: list[str] = []
    findings = out.get("findings") or []
    if not findings:
        lines.append("清单与现实一致")
    for f in findings:
        lines.append(f"[{f['severity']}] {f['kind']}: {f['msg']}")
    sg = out.get("station_gateway") or {}
    if sg.get("in_alert_surface") is False:
        lines.append(f"[info] 站网关(第三层): {sg.get('alert_surface_note') or '未纳入告警面'}"
                     f" ⇒ ⇒ {sg.get('why') or sg.get('state')}"
                     f" ⇒ ⇒ 这**不等于**「站网关正常」")
    return lines


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--notify", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    out = run(notify_on=a.notify)
    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        for line in render_lines(out):
            print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
