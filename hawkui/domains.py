"""观察域投影 —— 算力 / 存储 / 网络 三域(只读)。

为什么要有这一层:
  采集器写的是"每台机器的一堆指标", 现场发现层写的是"网段与设备",
  服务健康写的是"链路与端点" —— 三套形状, 谁都没法回答同一个问题:
  「这个对象现在什么状态? 凭什么这么判? 数据是几点的?」
  本模块把它们投影成**同一个对象形状**:
      对象 = 指标 × 阈值判定 × 证据 × 新鲜度
  三域因此可以横向比较, 也让"没采到"和"正常"彻底分开。

纪律(与本仓其它模块一致):
  · 只读: 不写 state.json / history.jsonl / alerts.json, 不改清单与阈值;
  · 阈值只来自 config/thresholds.toml(经 hawkui.thresholds.flatten), 本模块不硬编码数值;
  · 对象只来自清单(inventory/hosts.toml)与现场发现层, 不凭空造对象;
  · 没采到的指标一律 None 并标"未采集" —— 绝不用 0 或默认值冒充正常值;
  · 数据过期(age > 2 × 采样周期)的对象不参与阈值判定(旧数据不该报警, 也不该掩盖);
  · 每个指标带来源标注(collector / panel-direct), 两个通道的数值不混淆。

纯函数优先: 除 load_manifest 外不碰 I/O, 便于离线合同测试。
"""
from __future__ import annotations

import ipaddress
import os
import re
import tomllib
from pathlib import Path

try:
    # 阈值算子只有一个出处(>=): 面板与采集器必须用同一个口径判定同一个数值(DoD G7)。
    # ⚠ 这里**不许**再写死字面量 —— 2026-12-05 最终评审 M-3 指出这是第 4 处独立实现。
    from hawkui.thresholds import OP
except ImportError:  # python hawkui/server.py(hawkui/ 目录直接在 sys.path 上)
    from thresholds import OP

# 采样周期(采集器 5min 一轮)。新鲜度闸门 = 2 × 周期 = 10min。
SAMPLE_PERIOD_S = 300
STALE_AFTER_S = 2 * SAMPLE_PERIOD_S

# 数据来源标注: 两个通道都能提供指标时, 采集器优先(它是连续序列),
# 面板直读是兜底(新指标上线前, 采集器还没带上)。
SOURCE_COLLECTOR = "collector"
SOURCE_DIRECT = "panel-direct"

# 域定义: 每个域关心的指标与对象来源。
#
# ⚠ COMPUTE_METRICS 是**死常量**: 全仓只有这一处定义、没有任何消费方(算力域真正的
#   指标集是从 thresholds.toml 推导出来的, 见 compute_domain 的 metric_names =
#   阈值管得到的 ∪ COMPUTE_ALWAYS_METRICS)。它不会自动跟随口径变化 —— 改指标集时
#   真实口径看下面那个集合, 这里只当"算力域关心什么"的备忘清单, 别拿它当真源。
COMPUTE_METRICS = ("cpu_used_pct", "load_per_core", "mem_used_pct", "swap_used_pct",
                   "temp_c", "fan_rpm", "probe_ms", "sshbrute_10m", "sshbrute_today",
                   "swap_total_mb", "swap_free_mb", "oom_kills_total",
                   "sshkey_perm_bad", "sshkey_mode", "sshdir_mode", "sshhome_mode",
                   "ts_running", "ts_mode", "ts_gui_only")
STORAGE_METRICS = ("disk_used_pct",)
NETWORK_METRICS = ("neighbors", "hosts", "facilities", "pending", "rx_kbps", "tx_kbps")

# 算力域"总是显示"的指标 —— 没有阈值组也能出现在机器卡上(作为上下文行, 不参与判定)。
# 与阈值推导出的指标集并集: 阈值新增一个组会自动多一项, 而这里的成员是【无阈值】
# 的只读信号 —— 采到了就显示, 采不到就显示"未采集", 但永远不会越线报警。
#   fan_rpm/probe_ms: 老成员(风扇转速/探测延迟)
#   swap_total_mb/swap_free_mb/oom_kills_total: 2026-12-05 内存现场信号
#     (绝对 swap 容量/剩余、Linux oom_kill 累计)—— 无阈值组 ⇒ 只能显示, 不能判定。
#   sshkey_mode/sshdir_mode: 2026-12-05 SSH 授权层信号(authorized_keys 与 ~/.ssh
#     的八进制权限位)—— 只有 [sshkey_perm_bad] 有阈值组, 权限位本身无阈值组,
#     不进这个集合就只能在 state 里躺着、面板上看不见(采到了却是死条目)。
#     ⚠ 权限位量的是**软链目标**(探针三处统一 stat -L, 与 sshd 的 realpath/fstat 口径一致)。
#   sshhome_mode: 同上, 家目录的权限位(判定覆盖三处, 显示也要三处齐)。
#   ts_running/ts_mode: 2026-12-05 Tailscale 运行形态(0/1 与形态文本 daemon|app|none)——
#     只有 [ts_gui_only] 有阈值组, 形态文本本身无阈值组,
#     不进这个集合就只能在 state 里躺着、面板上看不见(采到了却是死条目)。
COMPUTE_ALWAYS_METRICS = ("fan_rpm", "probe_ms",
                          "swap_total_mb", "swap_free_mb", "oom_kills_total",
                          "sshkey_mode", "sshdir_mode", "sshhome_mode",
                          "ts_running", "ts_mode")

# 哨兵类指标(对外连通性/真实性)归网络域, 不占算力域的机器卡。
SENTINEL_METRICS = ("derp_bj_fail", "derp_sh_fail", "dns_poison_fail", "intranet_fail")
# 出口路径指标也归网络域。
EGRESS_METRIC = "egress_via"

METRIC_UNITS = {
    "cpu_used_pct": "%", "mem_used_pct": "%", "swap_used_pct": "%",
    "disk_used_pct": "%", "load_per_core": "x", "temp_c": "°C",
    "fan_rpm": "rpm", "probe_ms": "ms", "sshbrute_today": "次",
    "sshbrute_10m": "次/10m",
    "therm_pressure": "",
    "panic_count_24h": "次", "tb_ip_acio_fw_2m": "次/2m", "swap_total_mb": "MB", "swap_free_mb": "MB",
    "oom_kills_total": "次",
    "neighbors": "台", "hosts": "台", "facilities": "台", "pending": "台",
    "rx_kbps": "kbps", "tx_kbps": "kbps",
    "sshkey_perm_bad": "", "sshkey_mode": "", "sshdir_mode": "", "sshhome_mode": "",
    "omlx_loaded_models": "个", "omlx_loading_models": "个",
    "omlx_loaded_gb": "GB", "omlx_budget_gb": "GB", "omlx_load_headroom_gb": "GB",
}

# 主机可达性: 采集器写 state, 这里只做展示口径(阈值真源仍是 thresholds.toml 的 [reach])。
# 服务端 fault_layer 的五档 → 本模块的判定档。expected/not_collected 是契约内的不可达,
# 不是故障 ⇒ 记 none, 原因写进 issues。
FAULT_LAYER_STATUS = {
    "ok": "ok",
    "fault": "crit",
    "transient": "warn",
    "expected": "none",
    "not_collected": "none",
}

# 卷用量键规则(与 probes.d/vol_usage.sh 逐字一致):
#   挂载点 basename → 大写 → 非字母数字换 _ → vol_<BASE>_used_pct
#   (/Volumes/MODEL-STORE ⇒ vol_MODEL_STORE_used_pct)
_VOL_KEY_RE = re.compile(r"^vol_([A-Z0-9_]+)_used_pct$")
# 前缀阈值组: vol_<BASE>_used_pct 这类动态键共用 [vol_used_pct] 组。
VOL_THRESHOLD_GROUP = "vol_used_pct"

# macOS 热压力级别 → 中文(与 Apple 的 thermalState 枚举同义:
#   0=nominal 名义 · 1=fair 尚可 · 2=serious 严重 · 3=critical 危急)
THERM_PRESSURE_LABELS = {0: "名义", 1: "尚可", 2: "严重", 3: "危急"}


def load_manifest(path) -> dict:
    """读清单四张表 → {hosts: {id: row}, volumes: [...], facilities: [...], endpoints: [...]}。

    与 server.load_inventory 的区别: 这里连 [[volume]] / [[facility]] 一起读 ——
    观察域的对象来自这三张表, 不是只有机器。
    """
    p = Path(path)
    try:
        data = tomllib.loads(p.read_text())
    except (OSError, tomllib.TOMLDecodeError):
        return {"hosts": {}, "volumes": [], "facilities": [], "endpoints": []}
    hosts = {}
    for row in data.get("host") or ():
        if isinstance(row, dict) and row.get("id"):
            hosts[row["id"]] = row
    return {
        "hosts": hosts,
        "volumes": [r for r in (data.get("volume") or ()) if isinstance(r, dict)],
        "facilities": [r for r in (data.get("facility") or ()) if isinstance(r, dict)],
        "endpoints": [r for r in (data.get("endpoint") or ()) if isinstance(r, dict)],
    }


def volume_key(mount: str) -> str:
    """挂载点 → 卷用量指标键。规则必须与 probes.d/vol_usage.sh 一致。"""
    base = os.path.basename(str(mount or "").rstrip("/"))
    key = re.sub(r"[^A-Z0-9]", "_", base.upper())
    return f"vol_{key}_used_pct"


def parse_mounts(text: str) -> dict:
    """vol_mounts 的 "BASE:pct,BASE:pct" → {BASE: pct}(现场已挂载的外置卷全集)。"""
    out: dict = {}
    for item in str(text or "").split(","):
        item = item.strip()
        if not item or ":" not in item:
            continue
        base, _, pct = item.rpartition(":")
        base = base.strip()
        if not base:
            continue
        try:
            out[base] = float(pct)
        except ValueError:
            continue
    return out


def _rules_by_metric(rules) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for rule in rules or ():
        metric = (rule or {}).get("metric")
        if not metric:
            continue
        out.setdefault(metric, []).append(rule)
    return out


def _rules_for_metric(by_metric: dict, metric: str) -> list[dict]:
    """指标 → 适用的阈值规则。

    卷用量的键名带挂载点(动态), 采集器逐键匹配不到 ⇒ 用【前缀组】
    [vol_used_pct] 覆盖所有 vol_*_used_pct(见 config/thresholds.toml 说明)。
    """
    rules = list(by_metric.get(metric) or ())
    if rules:
        return rules
    if _VOL_KEY_RE.match(metric):
        return list(by_metric.get(VOL_THRESHOLD_GROUP) or ())
    return []


def _metric_status(value, metric_rules) -> tuple[str, dict | None]:
    """按阈值判一个指标 → (status, 命中的规则)。

    op 语义: 规则自带 op; 默认取 hawkui.thresholds.OP(唯一出处, ">=")。
    ">=" 与采集器 tools/collect.py 的 breaches() 一致, 避免"值恰等于阈值"时两边判定分歧
    (2026-12-05 修正; 2026-12-05 最终评审 M-3 要求默认值也走同一个常量)。
    """
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "none", None
    if not metric_rules:
        # 没有阈值 = 无从判定 ⇒ none(不是 ok)。"ok" 的含义是"按阈值判定通过"。
        return "none", None
    hit = None
    for rule in metric_rules or ():
        op = rule.get("op", OP)
        if op not in (">", ">="):
            continue
        limit = rule.get("value")
        if not isinstance(limit, (int, float)):
            continue
        crossed = value > limit if op == ">" else value >= limit
        if crossed:
            # 取最严重的一条(crit 优先; 同级取更小的阈值)
            if hit is None or (rule.get("severity") == "crit") or (
                    hit.get("severity") != "crit" and limit < hit.get("value", 1e18)):
                hit = rule
    if hit is None:
        return "ok", None
    return (hit.get("severity") or "warn"), hit


def _metric_view(value, metric_rules, metric: str, source: str | None = None) -> dict:
    status, hit = _metric_status(value, metric_rules)
    # 文本型指标(形态类, 如 ts_mode)也是有效读数: 非空字符串就算采到了,
    # 原样显示; 它没有数值阈值 ⇒ status 保持 none(不参与判定)。
    is_text = isinstance(value, str) and value != ""
    collected = (isinstance(value, (int, float)) and not isinstance(value, bool)) or is_text
    view = {
        "metric": metric,
        "value": value if collected else None,
        "unit": METRIC_UNITS.get(metric, ""),
        "status": status,
        "threshold": hit.get("value") if hit else None,
        "severity": hit.get("severity") if hit else None,
        "collected": collected,
        "source": source,
    }
    # 类别型指标给中文标签(前端优先显示 label, 没有才显示数值)
    if metric == "therm_pressure" and collected:
        label = THERM_PRESSURE_LABELS.get(int(value))
        if label:
            view["label"] = label
    return view


def _worst(statuses) -> str:
    order = {"crit": 4, "warn": 3, "stale": 2, "unknown": 1, "ok": 0, "none": 0}
    worst = "ok"
    for s in statuses:
        if order.get(s, 0) > order.get(worst, 0):
            worst = s
    return worst


def _freshness(host: dict, now: float) -> dict:
    observed = host.get("observed_at")
    age = host.get("observation_age_s")
    if not isinstance(age, (int, float)) and isinstance(observed, (int, float)):
        age = round(now - observed, 1)
    stale = isinstance(age, (int, float)) and age > STALE_AFTER_S
    return {
        "observed_at": observed if isinstance(observed, (int, float)) else None,
        "age_s": age if isinstance(age, (int, float)) else None,
        "stale": bool(stale),
        "source": (host.get("observation_source") or {}).get("collector")
        or (host.get("observation_source") or {}).get("transport"),
    }


def _pick(collector_value, direct_value):
    """两个通道取同一个指标 → (值, 来源)。采集器优先(它是连续序列)。"""
    if collector_value is not None:
        return collector_value, SOURCE_COLLECTOR
    if direct_value is not None:
        return direct_value, SOURCE_DIRECT
    return None, None


def _host_reach_status(host: dict) -> str:
    """可达性判定 —— **直接用服务端已算好的 fault_layer**, 本模块不二次推断。

    fault_layer 口径(服务端 fault_layer()): ok / fault / transient / expected / not_collected。
    · expected(清单声明预期离线)与 not_collected(按契约不采集)是**契约内的不可达**,
      不是故障 ⇒ 记 none(不参与降级), 但要在 issues 里写明原因;
    · transient(单轮采样失败未达 confirm)⇒ warn, 不是故障;
    · fault(连续失败达 confirm 或指标越线)⇒ crit。
    """
    layer = host.get("fault_layer")
    if layer in FAULT_LAYER_STATUS:
        return FAULT_LAYER_STATUS[layer]
    state = host.get("state")
    return "ok" if state == "up" else "warn"


def compute_domain(hosts: dict, inventory: dict, rules, now: float,
                   direct: dict | None = None) -> dict:
    """算力域: 对象 = 机器。指标 = 利用率 + 热 + 延迟。"""
    by_metric = _rules_by_metric(rules)
    direct_hosts = (direct or {}).get("hosts") or {}
    objects = []
    # 指标集合 = 阈值管得到的那些(thresholds.toml 是真源) + 算力域自有指标。
    # 不用硬编码清单: 阈值新增一个组, 这里自动多一项, 不会出现"越线了却看不见"。
    # 存储/网络专属的指标不占算力域(它们在各自的域里有对象), 免得同一件事看两遍。
    excluded = (set(SENTINEL_METRICS) | {EGRESS_METRIC} | set(STORAGE_METRICS)
                | {VOL_THRESHOLD_GROUP})
    metric_names = sorted((set(by_metric) - excluded) | set(COMPUTE_ALWAYS_METRICS))
    for hid, host in sorted((hosts or {}).items()):
        inv = (inventory or {}).get(hid) or {}
        fresh = _freshness(host, now)
        dhost = direct_hosts.get(hid) or {}
        metrics = {}
        statuses = []
        for metric in metric_names:
            value, source = _pick(host.get(metric), dhost.get(metric))
            view = _metric_view(value, _rules_for_metric(by_metric, metric), metric, source)
            metrics[metric] = view
            if fresh["stale"]:
                # 过期数据不参与判定(旧数据不该报警, 也不该掩盖)
                view["status"] = "none"
            elif view["collected"]:
                statuses.append(view["status"])
        reach = _host_reach_status(host)
        if fresh["stale"]:
            overall = "stale"
        else:
            overall = _worst([reach] + statuses)
            # 契约内不可达(expected / not_collected)且没有指标越线 ⇒ 记"未采集",
            # 绝不能算成"正常"(那是在替一台没采到的机器背书)。
            if overall == "ok" and reach == "none":
                overall = "none"
        objects.append({
            "id": hid,
            "kind": "host",
            "name": inv.get("display_name") or host.get("display_name") or hid,
            "access_name": inv.get("access_name") or host.get("access_name") or hid,
            "site": inv.get("zone") or host.get("zone") or "",
            "role": inv.get("role") or host.get("role") or "",
            "tier": inv.get("tier") or host.get("tier") or "",
            "status": overall,
            "reach_status": reach,
            "metrics": metrics,
            "evidence": _evidence(fresh, direct, hid, now),
            "issues": _issues(inv, host, metrics, overall, fresh),
        })
    return _domain("compute", "算力", objects)


def _evidence(fresh: dict, direct: dict | None, hid: str, now: float) -> dict:
    """证据 = 采集通道的新鲜度 + 面板直读通道的新鲜度(有直读时才带)。"""
    evidence = dict(fresh)
    dhost = ((direct or {}).get("hosts") or {}).get(hid) or {}
    if dhost:
        observed = (direct or {}).get("observed_at")
        age = round(now - observed, 1) if isinstance(observed, (int, float)) else None
        evidence["direct"] = {
            "source": SOURCE_DIRECT,
            "observed_at": observed,
            "age_s": age,
            "stale": bool(age is not None and age > STALE_AFTER_S),
        }
    return evidence


def _issues(inv: dict, host: dict, metrics: dict, overall: str, fresh: dict) -> list[str]:
    out = []
    if fresh.get("stale"):
        age = fresh.get("age_s")
        out.append(f"数据过期(最后样本 {age:.0f}s 前)" if isinstance(age, (int, float))
                   else "数据过期")
    if overall in ("crit", "warn"):
        # 列出所有越线指标(不只与总判定同级的那一个 —— 一次可能同时越多条线)
        for metric, view in metrics.items():
            if view.get("status") in ("crit", "warn") and view.get("threshold") is not None:
                out.append(f"{metric}={view['value']} 越过阈值 {view['threshold']}")
    layer = host.get("fault_layer")
    if layer == "expected":
        out.append("清单声明预期离线(非故障)")
    elif layer == "not_collected":
        out.append("按契约未采集(无 SSH 入口, 非故障)")
    elif layer == "transient":
        out.append("本轮采样失败(未达连续失败阈值)")
    elif layer == "fault":
        # fault 有两种来源: 连续采集失败, 或指标越线。指标越线的原因上面已列,
        # 这里只补可达性这一种, 别把指标越线说成"采集失败"。
        if host.get("status") in ("down", "noaccess", "timeout"):
            out.append("连续采集失败已达故障阈值")
    if not any(v.get("collected") for v in metrics.values()):
        out.append("未采集到任何指标")
    return out


def _host_volumes(host: dict, dhost: dict) -> tuple[dict, dict, bool]:
    """该机的现场卷状态 → ({BASE: pct}, {BASE: 来源}, 现场清单是否已知)。

    两个通道合并: 采集器的 vol_mounts(全集文本)与逐卷数值键优先,
    面板直读兜底(采集器还没带上新探针时)。

    第三项"现场清单是否已知"很关键: 没采到卷清单 ≠ 现场没有这个卷。
    没采到 ⇒ 一律记 none(未采集), 不能拿"没数据"说成"现场不一致"。
    """
    usage: dict = {}
    source: dict = {}
    known = False
    for channel, bag in ((SOURCE_COLLECTOR, host or {}), (SOURCE_DIRECT, dhost or {})):
        text = bag.get("vol_mounts")
        if isinstance(text, str) and text:
            known = True
            for base, pct in parse_mounts(text).items():
                if base not in usage:
                    usage[base] = pct
                    source[base] = channel
        for key, value in bag.items():
            m = _VOL_KEY_RE.match(str(key))
            if not m:
                continue
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                continue
            base = m.group(1)
            if base not in usage:
                usage[base] = float(value)
                source[base] = channel
    return usage, source, known


def storage_domain(hosts: dict, volumes, rules, now: float, *,
                   direct: dict | None = None, history: dict | None = None,
                   thresholds_raw: dict | None = None) -> dict:
    """存储域: 对象 = 外置卷 + 主机根盘 + 每台机器的卷挂载一致性。

    台账声明 not-mounted 的卷是**已知状态**, 不是故障 ⇒ 不报异常, 只标"未挂载"。
    台账说 mounted 但现场没看到 ⇒ 那是真不一致(warn); 现场多出没登记的卷 ⇒ 同样报出来。
    """
    try:
        from .forecast import forecast as _fc
    except ImportError:      # 以脚本方式导入时(非包)
        from forecast import forecast as _fc
    by_metric = _rules_by_metric(rules)
    raw = thresholds_raw or {}
    direct_hosts = (direct or {}).get("hosts") or {}
    hist = history or {}
    objects = []

    # 台账按机器分组(现场多出未登记卷要挂在机器级对象上)
    by_host: dict[str, list] = {}
    for vol in volumes or ():
        by_host.setdefault(vol.get("host"), []).append(vol)

    for hid, vlist in sorted(by_host.items(), key=lambda kv: (str(kv[0]))):
        host = (hosts or {}).get(hid) or {}
        dhost = direct_hosts.get(hid) or {}
        live, live_source, live_known = _host_volumes(host, dhost)
        declared_bases = set()
        for vol in vlist:
            declared_bases.add(_vol_base(vol.get("mount")))
        # 没采到卷清单 ⇒ 一律不判"现场多出/现场未见"(那是拿没数据当证据)
        extra = sorted(base for base in live if base not in declared_bases) if live_known else []
        missing = sorted(base for base in declared_bases if base not in live) if live_known else []
        objects.append(_volume_host_object(hid, host, vlist, live, extra, missing, live_known))

        for vol in vlist:
            base = _vol_base(vol.get("mount"))
            key = volume_key(vol.get("mount") or "")
            declared_mounted = (vol.get("state") or "").strip() == "mounted"
            mounted_live = base in live
            usage = live.get(base)
            source = live_source.get(base)
            # 台账可以声明某卷【不做容量判定】(capacity_managed = false):
            #   例 infer-01-aux —— 8.3 MB 的 USB 显示适配器小卷, 登记它只是"别把它当成大盘",
            #   它的 80% 已用没有容量含义 ⇒ 不套 [vol_used_pct] 线, 只显示用量比例。
            capacity_managed = vol.get("capacity_managed", True) is not False
            rules = _rules_for_metric(by_metric, key) if capacity_managed else []
            view = _metric_view(usage, rules, key, source)
            issues = []
            if not capacity_managed:
                issues.append("台账声明该卷不做容量判定(只显示用量比例)")
            if not declared_mounted:
                if live_known and mounted_live:
                    status = "warn"
                    issues.append(f"台账声明未挂载, 现场已挂载({vol.get('mount')}) —— 台账待更新")
                else:
                    # 已知状态(台账说没挂, 现场也没挂/没采到) ⇒ 不是故障, 也不是"正常"
                    status = "none"
                    issues.append("台账声明未挂载(已知状态, 非故障)")
            elif not live_known:
                # 没采到卷清单 ⇒ 无从核对挂载一致性 ⇒ 记未采集, 不记"现场未见"
                status = "none"
                issues.append("未采集到该机的卷清单(无法核对挂载一致性)")
            elif not mounted_live:
                status = "warn"
                issues.append(f"台账声明已挂载({vol.get('mount')}), 现场未见该卷")
            else:
                status = view["status"]
                if view["status"] in ("crit", "warn"):
                    issues.append(f"{key}={view['value']} 越过阈值 {view['threshold']}")
                elif usage is None:
                    status = "none"
                    issues.append("已挂载但未采集到用量")
                elif not capacity_managed:
                    # 不做容量判定 ⇒ 该卷没有可报的异常(用量照常显示, 不着色成越线)
                    status = "ok"
            samples = (hist.get(hid) or {}).get(key) or []
            threshold = (raw.get(VOL_THRESHOLD_GROUP) or {}).get("warn")
            objects.append({
                "id": vol.get("id"),
                "kind": "volume",
                "name": f"{vol.get('role') or vol.get('id')} · {vol.get('mount') or '—'}",
                "site": (host.get("zone") or ""),
                "role": vol.get("role") or "",
                "status": status,
                "mounted": mounted_live,
                "declared_mounted": declared_mounted,
                "capacity_managed": capacity_managed,
                "host_id": hid,
                "mount": vol.get("mount") or "",
                "uuid": vol.get("uuid") or "",
                "size_bytes": vol.get("size_bytes"),
                "metrics": {key: view},
                "evidence": {
                    "source": "inventory/hosts.toml [[volume]] 台账 + 现场采集样本",
                    "observed_at": host.get("observed_at"),
                    "age_s": host.get("observation_age_s"),
                    "stale": False,
                },
                "forecast": _fc(samples, threshold, now=now) if capacity_managed else None,
                "issues": issues,
            })

    # 主机根盘
    for hid, host in sorted((hosts or {}).items()):
        usage = host.get("disk_used_pct")
        if usage is None:
            continue
        fresh = _freshness(host, now)
        view = _metric_view(usage, _rules_for_metric(by_metric, "disk_used_pct"),
                            "disk_used_pct", SOURCE_COLLECTOR)
        if fresh["stale"]:
            view["status"] = "none"
        samples = (hist.get(hid) or {}).get("disk_used_pct") or []
        threshold = (raw.get("disk_used_pct") or {}).get("warn")
        objects.append({
            "id": f"{hid}:root",
            "kind": "root_disk",
            "name": f"{host.get('display_name') or hid} · 系统盘",
            "site": host.get("zone") or "",
            "role": host.get("role") or "",
            "status": "stale" if fresh["stale"] else view["status"],
            "host_id": hid,
            "metrics": {"disk_used_pct": view},
            "evidence": fresh,
            "forecast": _fc(samples, threshold, now=now),
            "issues": [f"数据过期"] if fresh["stale"] else
                      ([f"磁盘已用 {view['value']}% 越过阈值 {view['threshold']}"]
                       if view["status"] in ("crit", "warn") else []),
        })
    return _domain("storage", "存储", objects)


def _vol_base(mount: str) -> str:
    """挂载点 → 卷基名(大写化, 与指标键同规则)。"""
    base = os.path.basename(str(mount or "").rstrip("/"))
    return re.sub(r"[^A-Z0-9]", "_", base.upper())


def _volume_host_object(hid: str, host: dict, vlist: list, live: dict,
                        extra: list, missing: list, live_known: bool) -> dict:
    """机器级"卷挂载一致性"对象 —— 台账 vs 现场的交叉核对落点。

    台账里没有、现场却挂着的卷 ⇒ "多出"(待确认); 台账说挂、现场没有 ⇒ "缺挂"。
    现场清单没采到 ⇒ 无从核对 ⇒ 记 none(未采集), 不记"一致"。
    """
    issues = []
    for base in extra:
        issues.append(f"现场多出未登记卷({base})")
    for vol in vlist:
        base = _vol_base(vol.get("mount"))
        if base in missing and (vol.get("state") or "").strip() == "mounted":
            issues.append(f"台账声明已挂载但现场未见({vol.get('mount')})")
    if not live_known:
        status = "none"
        issues.append("未采集到该机的卷清单(无法核对挂载一致性)")
    else:
        status = "warn" if issues else "ok"
    return {
        "id": f"{hid}:volumes",
        "kind": "volume_host",
        "name": f"{host.get('display_name') or hid} · 卷挂载一致性",
        "site": host.get("zone") or "",
        "role": host.get("role") or "",
        "status": status,
        "host_id": hid,
        "metrics": {
            "volumes_declared": _metric_view(len(vlist), None, "volumes_declared"),
            "volumes_live": _metric_view(len(live), None, "volumes_live"),
        },
        "evidence": {
            "source": "inventory/hosts.toml [[volume]] 台账 + 现场卷清单",
            "observed_at": host.get("observed_at"),
            "age_s": host.get("observation_age_s"),
            "stale": False,
        },
        "issues": issues,
    }


def network_domain(network_layer: dict, facilities, hosts: dict, rules, now: float,
                   *, thresholds_raw: dict | None = None) -> dict:
    """网络域: 对象 = 网段 + 网络设施 + 出口链路 + 对外哨兵。

    网段吞吐 = 落在该网段的机器的收发速率之和(按清单 LAN 地址归属)。
    """
    by_metric = _rules_by_metric(rules)
    raw = thresholds_raw or {}
    layer = network_layer or {}
    devices = layer.get("devices") or []
    by_ip = {d.get("ip"): d for d in devices if isinstance(d, dict)}

    # 主机 LAN 地址 → 网段
    host_ips: dict[str, list[str]] = {}
    for hid, host in (hosts or {}).items():
        for key in ("lan_ip",):
            ip = host.get(key)
            if isinstance(ip, str) and ip:
                host_ips.setdefault(ip, []).append(hid)
        for ip in (host.get("lan_ips") or ()):
            if isinstance(ip, str) and ip:
                host_ips.setdefault(ip, []).append(hid)

    objects = []
    for seg in layer.get("segments") or ():
        members = [d for d in devices if d.get("segment") == seg.get("cidr")]
        rx = tx = 0.0
        seen_hosts = set()
        for ip, hids in host_ips.items():
            if not _in_segment(ip, seg):
                continue
            for hid in hids:
                if hid in seen_hosts:
                    continue
                seen_hosts.add(hid)
                host = (hosts or {}).get(hid) or {}
                rx += host.get("net_rx_kbps") or 0
                tx += host.get("net_tx_kbps") or 0
        metrics = {
            "neighbors": _metric_view(seg.get("neighbors"), None, "neighbors"),
            "hosts": _metric_view(seg.get("hosts"), None, "hosts"),
            "facilities": _metric_view(seg.get("facilities"), None, "facilities"),
            "pending": _metric_view(seg.get("unregistered"), None, "pending"),
            "rx_kbps": _metric_view(int(rx) if rx else None, None, "rx_kbps"),
            "tx_kbps": _metric_view(int(tx) if tx else None, None, "tx_kbps"),
        }
        issues = []
        pending = seg.get("unregistered") or 0
        if pending:
            issues.append(f"{pending} 台清单外设备待确认")
        offline = seg.get("facilities_offline") or 0
        if offline:
            issues.append(f"{offline} 台已登记设施现场未见")
        objects.append({
            "id": f"seg:{seg.get('iface')}",
            "kind": "segment",
            "name": f"{seg.get('iface')} · {seg.get('net') or seg.get('cidr')}",
            "site": "",
            "role": "",
            "status": "warn" if issues else "ok",
            "gateway": seg.get("gateway"),
            "cidr": seg.get("net") or seg.get("cidr"),
            "metrics": metrics,
            "evidence": {"source": "采集中枢现场发现(ARP/默认路由/ping/管理口)",
                         "observed_at": layer.get("observed_at"), "age_s": None, "stale": False},
            "issues": issues,
        })

    # 网络设施对象(清单登记 + 现场状态)
    live_by_ip = {d.get("ip"): d for d in devices if isinstance(d, dict)}
    for fac in facilities or ():
        for ip in (fac.get("lan_ips") or ()):
            live = live_by_ip.get(str(ip))
            kind = (live or {}).get("kind") or "facility_offline"
            alive = bool((live or {}).get("alive"))
            objects.append({
                "id": f"{fac.get('id')}:{ip}",
                "kind": "facility",
                "name": fac.get("display_name") or fac.get("id") or str(ip),
                "site": fac.get("site") or "",
                "role": fac.get("kind") or "",
                "status": "ok" if alive else "warn",
                "ip": str(ip),
                "mac": (live or {}).get("mac") or "",
                "model": fac.get("model") or "",
                "vendor": fac.get("vendor") or "",
                "verified_at": fac.get("verified_at") or "",
                "metrics": {},
                "evidence": {"source": "inventory/hosts.toml [[facility]] + 现场发现",
                             "observed_at": layer.get("observed_at"), "age_s": None, "stale": False},
                "issues": [] if alive else ["已登记设施现场未见(可能掉线或地址漂移)"],
            })

    objects.append(_egress_object(hosts, raw))
    objects.extend(_sentinel_objects(hosts, by_metric))
    return _domain("network", "网络", objects)


def _egress_object(hosts: dict, raw: dict) -> dict:
    """出口链路对象 —— 出口冗余方案(2026-11-10)的运行面。

    采集器探针报 egress_via(当前出口网关), 主路网关取 thresholds.toml
    [egress].primary_gw。跑在备路上 ⇒ warn(主路可能故障或演练中)。
    """
    primary = (raw.get("egress") or {}).get("primary_gw")
    rows = []
    for hid, host in sorted((hosts or {}).items()):
        via = host.get(EGRESS_METRIC)
        if isinstance(via, str) and via:
            rows.append((hid, via))
    backup = [(hid, via) for hid, via in rows
              if primary and via not in (primary, "direct")]
    direct_count = sum(1 for _, via in rows if via == "direct")
    primary_count = sum(1 for _, via in rows if primary and via == primary)
    issues = []
    if backup:
        issues.append("运行在备路出口: " + ", ".join(f"{hid}({via})" for hid, via in backup))
    metrics = {
        "egress_primary": _metric_view(primary_count, None, "egress_primary"),
        "egress_backup": _metric_view(len(backup), None, "egress_backup"),
        "egress_direct": _metric_view(direct_count, None, "egress_direct"),
    }
    return {
        "id": "egress:primary",
        "kind": "egress",
        "name": f"外网出口 · 主路 {primary or '未定义'}",
        "site": "",
        "role": "",
        "status": "warn" if issues else "ok",
        "primary_gw": primary or "",
        "metrics": metrics,
        "evidence": {"source": "采集探针 egress_via + config/thresholds.toml [egress]",
                     "observed_at": None, "age_s": None, "stale": False},
        "issues": issues,
    }


def _sentinel_objects(hosts: dict, by_metric: dict) -> list[dict]:
    """对外哨兵对象 —— DNS 真实性 / DERP 中继 / 单位内网可达。

    每个哨兵一个对象: 任一机器失败 ⇒ 该对象降级, 并列出是哪几台。
    """
    labels = {
        "derp_bj_fail": "DERP 倒备中继(bd-bj)",
        "derp_sh_fail": "DERP 在役中继(derp.fshwjw.top)",
        "dns_poison_fail": "DNS 污染哨兵",
        "intranet_fail": "单位内网可达",
    }
    out = []
    for metric, label in labels.items():
        failing = []
        sampled = 0
        for hid, host in sorted((hosts or {}).items()):
            value = host.get(metric)
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                continue
            sampled += 1
            rules = by_metric.get(metric) or []
            status, _hit = _metric_status(value, rules)
            if status in ("crit", "warn"):
                failing.append((hid, value, status))
        if not sampled:
            continue
        worst = "warn" if failing else "ok"
        issues = [f"{hid} 失败({value})" for hid, value, _s in failing]
        out.append({
            "id": f"sentinel:{metric}",
            "kind": "sentinel",
            "name": f"对外哨兵 · {label}",
            "site": "",
            "role": "",
            "status": worst,
            "metrics": {
                metric: _metric_view(max((v for _h, v, _s in failing), default=0),
                                     by_metric.get(metric), metric, SOURCE_COLLECTOR),
                "sentinel_sampled": _metric_view(sampled, None, "sentinel_sampled"),
            },
            "evidence": {"source": "采集探针(每机一跳哨兵) + config/thresholds.toml",
                         "observed_at": None, "age_s": None, "stale": False},
            "issues": issues,
        })
    return out


def _in_segment(ip: str, seg: dict) -> bool:
    cidr = seg.get("net") or seg.get("cidr")
    if not cidr or "/" not in str(cidr):
        return False
    try:
        return ipaddress.ip_address(ip) in ipaddress.ip_network(str(cidr), strict=False)
    except ValueError:
        return False


def _domain(key: str, label: str, objects: list[dict]) -> dict:
    counts = {"total": len(objects), "ok": 0, "warn": 0, "crit": 0,
              "stale": 0, "unknown": 0, "none": 0}
    for obj in objects:
        status = obj.get("status") or "unknown"
        if status in counts:
            counts[status] += 1
        else:
            counts["unknown"] += 1
    return {"key": key, "label": label, "summary": counts, "objects": objects}


def build_domains(*, hosts: dict, inventory: dict, volumes, facilities, rules,
                  network_layer: dict | None = None, now: float | None = None,
                  sample_period_s: int = SAMPLE_PERIOD_S,
                  direct: dict | None = None, history: dict | None = None,
                  thresholds_raw: dict | None = None) -> dict:
    """三域汇总。hosts = state.json 的 hosts(已 project_host 投影)。

    direct  = 面板直读遥测 {hosts: {hid: {metric: value}}, observed_at}
    history = 容量序列 {hid: {metric: [(ts, value)]}} —— 只用于容量预测
    """
    import time as _time
    now = now if now is not None else _time.time()
    return {
        "type": "observation_domains",
        "generated_at": now,
        "sample_period_s": sample_period_s,
        "stale_after_s": sample_period_s * 2,
        "domains": {
            "compute": compute_domain(hosts, inventory, rules, now, direct=direct),
            "storage": storage_domain(hosts, volumes, rules, now, direct=direct,
                                      history=history, thresholds_raw=thresholds_raw),
            "network": network_domain(network_layer or {}, facilities, hosts, rules, now,
                                      thresholds_raw=thresholds_raw),
        },
    }
