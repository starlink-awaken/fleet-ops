"""告警阈值 —— 唯一事实源是 fleet-ops 仓的 config/thresholds.toml。

2026-12-04 SSOT 收敛(为什么改):
  旧形态 —— 面板 hawkui/config.json 自带一份 thresholds 列表(cpu>80 / mem>90 / disk>90 / load>2),
  面板再用 history.jsonl 自己判一遍。这是**第二套阈值 + 第二套判定**:
    · hub 用 config/thresholds.toml 的两档(warn/crit)判, 真实 firing 10 条;
    · 面板用自己的阈值判, 显示"当前 0 台命中"。
  两套结论长期打架, 面板等于在说谎 —— 用户看到的"0 台命中"不是事实。

  新形态 —— 只留一个来源:
    · 阈值: config/thresholds.toml(采集器真正在用的那份), 面板不再持有自己的阈值表;
    · 判定: hub 采集器判完的告警(alerts.json 的 firing 集合), 面板只做**投影**, 不再自己判;
    · 面板的指标视图、仪表着色、刻度线, 全部取同一份阈值 + 同一份判定。

本模块只放纯函数(解析 / 投影 / 改写), 不碰网络与文件之外的副作用, 便于离线合同测试。
"""
from __future__ import annotations

import re
import tomllib

# 面板可以编辑的组(数值型 warn/crit, 且是采集器真正拿来判的量)。
# 其余组(reach 策略 / egress / derp / dns / intranet 哨兵)是采集器专用语义,
# 面板看得见但不重复编辑 —— 避免又长出第二份能改但没人生效的副本。
EDITABLE_GROUPS = (
    "disk_used_pct", "mem_used_pct", "load_per_core", "cpu_used_pct",
    "temp_c", "swap_used_pct", "sshbrute_10m", "sshbrute_today", "vol_used_pct",
)

GROUP_LABELS = {
    "disk_used_pct": "数据卷已用 %",
    "mem_used_pct": "内存已用 %",
    "load_per_core": "负载 / 核",
    "cpu_used_pct": "CPU 已用 %",
    "temp_c": "温度 ℃",
    "swap_used_pct": "交换空间已用 %",
    "sshbrute_10m": "近 10 分钟 ssh 暴破次数（告警源）",
    "sshbrute_today": "今日 ssh 暴破次数（累计·信息性）",
    "vol_used_pct": "外置卷已用 %（前缀组：套用到所有 vol_* 卷用量）",
    # 采集器专用组: 面板看得见但不再复制一份可编辑的数值
    "derp_bj_fail": "DERP 倒备中继失败哨兵",
    "derp_sh_fail": "DERP 在役中继失败哨兵",
    "dns_poison_fail": "DNS 污染哨兵",
    "intranet_fail": "单位内网可达哨兵",
    "panic_count_24h": "近 24 小时内核 panic 次数",
    "tb_ip_acio_fw_2m": "雷电网桥 IP 激活时近 2 分钟 ACIO 固件重启次数（panic 前兆）",
    "sshkey_perm_bad": "SSH 授权层权限/属主哨兵（sshd 会静默忽略 authorized_keys）",
    "ts_gui_only": "Tailscale 形态哨兵（1=只有应用进程、没有 tailscaled 守护进程）",
}

# hub 的 check 名 → 面板的指标维度。只有能落到指标上的告警才进"阈值命中"视图;
# reach / svc / drift-* 不是指标, 它们在"告警处置"里全量呈现, 不该混进指标计数。
CHECK_TO_METRIC = {
    "disk": "disk_used_pct",
    "mem": "mem_used_pct",
    "load": "load_per_core",
    "cpu": "cpu_used_pct",
    "temp": "temp_c",
    "swap": "swap_used_pct",
    # 告警源是"近 10 分钟失败数"(2026-12-05 口径订正): 今日累计在公网 VPS 上
    # 必然单调爬升, 当告警源会让每台公网机天天 crit。
    "sshbrute": "sshbrute_10m",
    "panic": "panic_count_24h",
    "tb_ip_acio": "tb_ip_acio_fw_2m",
    # SSH 授权层(2026-12-05): check 名是 sshkey_perm, 落到指标维度 sshkey_perm_bad。
    # 不映射 ⇒ project_firing 会把这条告警整个跳过(面板"阈值命中"视图里看不见)。
    "sshkey_perm": "sshkey_perm_bad",
    # Tailscale 运行形态(2026-12-05): check 名是 ts_gui, 落到指标维度 ts_gui_only。
    "ts_gui": "ts_gui_only",
    # oMLX 加载态(2026-12-06): 权重占用 / 同时正在加载的模型数。
    "omlx_load": "omlx_loaded_gb",
    "omlx_loading": "omlx_loading_models",
}

# 段头可能带行尾注释(如 "[disk_used_pct]      # 数据卷已用百分比")
_SECTION_RE = re.compile(r"^\[([A-Za-z0-9_]+)\]\s*(#.*)?$")
_ASSIGN_RE = re.compile(r"^(\s*)(warn|crit)(\s*=\s*)(.+?)\s*$")


# 规则算子 —— 面板判定阈值用的比较符, 是仓内**唯一**的 op 出处。
#
# 口径: v >= 阈值 ⇒ 越线(与采集器 tools/collect.py 的 breaches() 完全一致)。
# 2026-12-05: 此前是 ">" —— 值恰等于阈值时采集器判 crit、面板判 ok, 两边打架。
#
# 消费方:
#   · flatten()      —— 产出规则行, 面板与前端都读它;
#   · project_firing() —— 投影行的 op 必须与触发它的规则同口径(否则面板显示
#                        "CPU 已用 % > 90", 而实际是 ">= 90" 触发的);
#   · hawkui/web/app.js 的 THRESHOLD_OP —— 前端过滤器用的 op, 必须与本常量一致;
#     该一致性由 tests/test_hawkui_ui_contract.py 的静态守卫强制(失配即测试红)。
OP = ">="


def parse(text: str) -> dict:
    """thresholds.toml 原文 → 原始 dict。"""
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return {}


def flatten(raw: dict) -> list[dict]:
    """原始 dict → 面板可评估的规则行 [{metric, op, value, severity}]。

    两档 warn/crit 展开成两条规则: 面板的刻度线取同指标里最小的阈值(最先越线的那条),
    与既有 thresholdFor 语义一致。

    op 语义统一为 ">=": 采集器 tools/collect.py 的 breaches() 用的就是 >=,
    面板若用 ">" 会出现"值恰等于阈值时采集器判 crit、面板判 ok"的分歧。
    """
    out: list[dict] = []
    for group, body in (raw or {}).items():
        if not isinstance(body, dict):
            continue
        for severity in ("warn", "crit"):
            value = body.get(severity)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            out.append({"metric": group, "op": OP, "value": value, "severity": severity})
    return out


def group_values(raw: dict) -> dict[str, dict]:
    """原始 dict → {组: {warn, crit}}(只含数值型的 warn/crit)。"""
    out: dict[str, dict] = {}
    for group, body in (raw or {}).items():
        if not isinstance(body, dict):
            continue
        row = {}
        for severity in ("warn", "crit"):
            value = body.get(severity)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            row[severity] = value
        if row:
            out[group] = row
    return out


def groups_view(raw: dict) -> list[dict]:
    """给管理页渲染用: 每个阈值组一行(group / label / warn / crit / editable)。"""
    values = group_values(raw)
    rows = []
    for group in EDITABLE_GROUPS:
        row = values.get(group, {})
        rows.append({
            "group": group,
            "label": GROUP_LABELS.get(group, group),
            "warn": row.get("warn"),
            "crit": row.get("crit"),
            "editable": True,
        })
    for group, row in values.items():
        if group in EDITABLE_GROUPS:
            continue
        rows.append({
            "group": group,
            "label": GROUP_LABELS.get(group, group),
            "warn": row.get("warn"),
            "crit": row.get("crit"),
            "editable": False,
        })
    return rows


def _format_number(value, old_text: str) -> str:
    """按旧值的字面形态写回(旧的带小数点 ⇒ 新的也带小数点)。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"阈值必须是数字: {value!r}")
    if ("." in old_text or "e" in old_text.lower()) and float(value).is_integer():
        return f"{float(value):.1f}"
    return str(value)


def apply_groups(text: str, groups: list[dict]) -> str:
    """按组改写 thresholds.toml 的 warn/crit 数值, 注释与结构原样保留。

    只改 EDITABLE_GROUPS 里出现的组; 组不存在或缺字段则不动。
    """
    wanted = {}
    for row in groups or []:
        group = (row or {}).get("group")
        if group in EDITABLE_GROUPS:
            wanted[group] = row
    if not wanted:
        return text
    out: list[str] = []
    current: str | None = None
    for line in text.splitlines():
        stripped = line.strip()
        m = _SECTION_RE.match(stripped)
        if m:
            current = m.group(1)
        else:
            am = _ASSIGN_RE.match(line)
            if am and current in wanted:
                key = am.group(2)
                new_value = (wanted[current] or {}).get(key)
                if isinstance(new_value, (int, float)) and not isinstance(new_value, bool):
                    line = f"{am.group(1)}{key}{am.group(3)}{_format_number(new_value, am.group(4))}"
        out.append(line)
    return "\n".join(out) + "\n"


def validate_groups(groups) -> list[dict]:
    """校验前端提交的阈值组; 非法即抛 ValueError(调用方回 400)。"""
    if not isinstance(groups, list) or not groups:
        raise ValueError("groups 必须是非空列表")
    out: list[dict] = []
    seen: set[str] = set()
    for row in groups:
        if not isinstance(row, dict):
            raise ValueError(f"非法阈值组: {row!r}")
        group = row.get("group")
        if group not in EDITABLE_GROUPS:
            raise ValueError(f"不可编辑的阈值组: {group!r}")
        if group in seen:
            raise ValueError(f"阈值组重复: {group!r}")
        seen.add(group)
        clean = {"group": group}
        for key in ("warn", "crit"):
            value = row.get(key)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{group}.{key} 必须是数字")
            clean[key] = value
        out.append(clean)
    return out


def project_firing(alerts: dict, rules: list[dict], hosts: dict | None = None) -> list[dict]:
    """hub 的 firing 告警 → 面板的"指标越线"视图。

    alerts: {f"{host}/{check}": {host, check, severity, count, msg, last_ts, ...}}
    hosts:  state.json 的 hosts(取当前采样值, 给出"实测多少 / 阈值多少")
    输出沿用既有 custom_alerts 的字段形状, 前端与 swiftbar 不用改契约。
    """
    by_metric: dict[str, dict] = {}
    for rule in rules or []:
        by_metric.setdefault(rule["metric"], {})[rule.get("severity", "warn")] = rule
    hosts = hosts or {}
    rows: list[dict] = []
    for alert in (alerts or {}).values():
        if not isinstance(alert, dict) or alert.get("status") != "firing":
            continue
        metric = CHECK_TO_METRIC.get(alert.get("check") or "")
        if not metric:
            continue
        severity = alert.get("severity") or "warn"
        rule = by_metric.get(metric, {}).get(severity) or by_metric.get(metric, {}).get("warn")
        sample = (hosts.get(alert.get("host")) or {}).get(metric)
        rows.append({
            "host": alert.get("host"),
            "metric": metric,
            # op 与触发这条告警的规则同口径(规则行自带 op, 来自 flatten()) ——
            # 面板显示的 ">= 90" 必须就是真判据, 不能与实际比较符打架。
            "op": (rule or {}).get("op", OP),
            "value": sample if isinstance(sample, (int, float)) else None,
            "threshold": rule["value"] if rule else None,
            "for_minutes": 0,
            "severity": severity,
            "check": alert.get("check"),
            "count": alert.get("count", 0),
            "msg": alert.get("msg", ""),
            "ts": alert.get("last_ts"),
        })
    rows.sort(key=lambda r: (r["host"] or "", r["metric"]))
    return rows
