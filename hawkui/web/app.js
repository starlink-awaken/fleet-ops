/* HawkUI-Fleet 前端 — Vue3 global build + ECharts,零构建。
 *
 * 信息架构（设计规格 §4）：机器墙优先。
 *   首屏 = 舰队摘要 → 需要关注 → 舰队趋势 → 观测链路状态带 → 工具条 → 机器墙
 *   观测链路的 7 个明细面板收进右侧抽屉(#obsDrawer)，字段一个不删。
 *
 * 三条硬规则：
 *   1. 状态色只表达状态（ok/warn/crit/idle），维度色只表达分组（zone/系列）。
 *   2. 越线判定归属服务端（custom_alerts / breaches），前端不二次推断；
 *      阈值刻度只用 thresholds 配置画刻度线。
 *   3. 观测语义必须显式呈现：新鲜度、来源、结果、沿用、失败原因。
 */
"use strict";

const { createApp, reactive, ref, computed, watch, nextTick, onMounted, onBeforeUnmount } = Vue;

/* ── 指标与维度映射 ── */
const METRIC_NAMES = {
  cpu_used_pct: "CPU %", mem_used_pct: "内存 %", disk_used_pct: "磁盘 %",
  load_per_core: "负载/核", swap_used_pct: "Swap %", net_rx_kbps: "下载 kbps",
  net_tx_kbps: "上传 kbps", probe_ms: "探测延迟 ms",

  // 2026-12-05 单位站新增指标(文案口径与 hawkui/thresholds.py 的 GROUP_LABELS 一致,
  // 否则机器卡与告警行只能显示原始键名)
  panic_count_24h: "近 24 小时内核 panic 次数", sshkey_perm_bad: "SSH 授权层权限/属主哨兵",
  ts_gui_only: "Tailscale 形态哨兵", ts_mode: "Tailscale 运行形态",
  ts_running: "Tailscale 是否在运行",
  swap_total_mb: "交换空间总量 MB", swap_free_mb: "交换空间剩余 MB",
  oom_kills_total: "OOM 累计次数",
  sshkey_mode: "SSH 授权文件权限位", sshdir_mode: "SSH 目录权限位",
  sshhome_mode: "SSH 家目录权限位",
  temp_c: "温度 °C", fan_rpm: "风扇 RPM",
};
const ZONE_NAMES = { home: "家庭", lab: "实验网", cloud: "公网 VPS", mobile: "移动", unmanaged: "未纳管" };
const ZONE_COLORS = {
  home: "#12867a", lab: "#6f55c4", cloud: "#1f72bd", mobile: "#c44a64",
  unmanaged: "#64748b", "?": "#75879c",
};
const STATUS_NAMES = {
  up: "正常", down: "不可达", timeout: "采集超时", noaccess: "无法采集",
  relay_unreachable: "中继路径不可达",
  skipped: "未采集", warn: "警告", crit: "严重", unknown: "未知",
};
const STATUS_COLORS = {
  up: "#12875a", down: "#d23a44", warn: "#ad6c0e", crit: "#d23a44",
  unknown: "#64748b", timeout: "#ad6c0e", noaccess: "#ad6c0e", skipped: "#64748b",
  relay_unreachable: "#ad6c0e",
};
/* 状态 → 色调（只用于状态语义） */
const STATUS_TONE = {
  up: "ok", down: "crit", crit: "crit", warn: "warn",
  timeout: "warn", noaccess: "warn", skipped: "idle", unknown: "idle",
  relay_unreachable: "warn",
};
/* 状态 → 严重度排序（越小越严重） */
const STATUS_SEVERITY = {
  down: 0, crit: 0, timeout: 1, noaccess: 1, warn: 2, skipped: 3, unknown: 3, up: 4,
  relay_unreachable: 1,
};
const PROBLEM_STATUSES = new Set(["down", "crit", "warn", "timeout", "noaccess", "relay_unreachable"]);
/* 可达 = 采到了样本(up/warn/crit)；"在线"不得把有样本但指标越线的主机算成不可达。
   健康(无越线)与可达是两个口径, 前端分开计数, 不互相冒充。 */
const REACHABLE_STATUSES = new Set(["up", "warn", "crit", "relay_unreachable"]);
/* 主机 breaches 的键名 → 指标名 */
const BREACH_KEY = {
  cpu_used_pct: "cpu", mem_used_pct: "mem", disk_used_pct: "disk",
  load_per_core: "load", swap_used_pct: "swap",
  temp_c: "temp",   // 采集器 breaches 的键名是 check 名(collect.py: temp)
};
/* 观测结果 / 传输通道的中文化（消除 raw success / latast 枚举） */
const OBS_RESULT_TEXT = {
  success: "已采集", failure: "采集失败", failed: "采集失败", timeout: "超时",
  skipped: "未采集", unknown: "未知", error: "采集失败",
  relay_unreachable: "中继路径不可达(节点在线)",
};
const TRANSPORT_TEXT = {
  tailnet: "Tailnet", lan: "LAN", ssh: "SSH", local: "本机", unknown: "未知通道",
};
const HEALTH_STATE_TEXT = {
  FRESH: "新鲜", STALE: "已过期", UNAVAILABLE: "不可用", DISABLED: "未启用",
  DEGRADED: "降级", PASS: "正常", FAIL: "失败",
};
const ZONE_RING = { home: 0.30, lab: 0.56, cloud: 0.80, mobile: 0.96, unmanaged: 1.0 };
const ZONE_RING_ORDER = ["home", "lab", "cloud", "mobile", "unmanaged"];
/* Tailscale DERP 区码 → 中文名(未收录的区码原样显示, 不猜) */
const RELAY_LABELS = { bjc: "北京中继", shanghai: "上海中继", direct: "直连" };
/* 站点泳道里的排序: T0 核心在前, 其次 T1/T2 */
const TIER_RANK = { T0: 0, T1: 1, T2: 2, "?": 3 };

/* ── 格式化 ── */
const fmt1 = v => (typeof v === "number" ? v.toFixed(1).replace(/\.0$/, "") : "—");
const fmt0 = v => (typeof v === "number" ? Math.round(v) : "—");
const pct = v => (typeof v === "number" ? Math.max(0, Math.min(100, v)) + "%" : "0%");
const fmtK = v => (v == null ? "—" : v >= 1000 ? (v / 1000).toFixed(1) + "M" : fmt0(v) + "K");
const fmtTs = t => new Date(t * 1000).toLocaleTimeString("zh-CN");
const fmtBackupTs = t => new Date(t * 1000).toLocaleString("zh-CN");
const fmtAge = s => (s == null || s > 1e8 ? "—" : s < 90 ? Math.round(s) + "s 前" : Math.round(s / 60) + "m 前");
const fmtDur = s => {
  if (!s || s < 0) return "—";
  const d = Math.floor(s / 86400);
  if (d > 0) return d + "天";
  const h = Math.floor(s / 3600);
  return h > 0 ? h + "时" : Math.floor(s / 60) + "分";
};
const metricName = m => METRIC_NAMES[m] || m;
const zoneName = z => ZONE_NAMES[z] || z || "—";
const statusName = s => STATUS_NAMES[s] || s || "未知";
const zoneColor = z => ZONE_COLORS[z] || ZONE_COLORS["?"];
/* 清单显式声明"预期离线"的机器: 长期关机/端口未开放 ⇒ 不可达属预期, 不是故障 */
// ⚠⚠⚥ relay_unreachable 也算「离线」⇒ ⇒ 它在拓扑里**连不上**(台账 §0.73)
const OFFLINE_STATUSES = new Set(["down", "noaccess", "timeout", "relay_unreachable"]);
/* 采集失败类状态(连不上/超时/连上但采不到)—— 与"指标越线"(crit/warn)分开处理 */
const UNREACHABLE_STATUSES = new Set(["down", "noaccess", "timeout"]);
/* 故障分层由服务端按告警同口径算出(reach.confirm), 前端只消费不二次推断:
   expected 预期离线 / not_collected 按清单不采集 / transient 瞬时抖动 / fault 持续故障 / ok */
const isExpectedOffline = h => (h?.fault_layer
  ? h.fault_layer === "expected"
  : (Boolean(h?.expected_offline) && OFFLINE_STATUSES.has(h?.status)));
const isNotCollected = h => h?.fault_layer === "not_collected";
const isTransient = h => h?.fault_layer === "transient";
const isFault = h => h?.fault_layer === "fault";
/* 持续故障的色调: noaccess 只提醒不叫醒(对端有响应只是采不到), 与 thresholds [reach] 一致 */
const FAULT_TONE = { down: "crit", timeout: "crit", noaccess: "warn" };
const statusPill = h => {
  if (isExpectedOffline(h) || isNotCollected(h)) return "idle";
  if (isTransient(h)) return "warn";
  if (isFault(h) && UNREACHABLE_STATUSES.has(h?.status)) return FAULT_TONE[h.status] || "crit";
  return STATUS_TONE[h?.status] || "idle";
};
const statusText = h => {
  if (isExpectedOffline(h)) return "预期离线";
  if (isNotCollected(h)) return "按清单不采集";
  if (isTransient(h)) return "瞬时抖动";
  const st = h?.status;
  if (isFault(h) && UNREACHABLE_STATUSES.has(st)) {
    if (st === "down") return "持续不可达";
    if (st === "timeout") return "持续超时";
    if (st === "noaccess") return "持续无法采集";
    if (st === "relay_unreachable") return "持续中继路径不可达(节点在线)";
  }
  return statusName(st);
};
const hostLabel = h => h.display_name || h.access_name || h.id;

/* ── 服务检查文案 ── */
const SERVICE_CHECK_RESULTS = {
  PASS: "通过", RETIRED: "已退役", TIMEOUT: "超时", UNAVAILABLE: "不可用", QUERY_FAILED: "查询失败",
  PROBE_UNAVAILABLE: "探测不可用", DNS_ERROR: "DNS 错误", NOT_AUTHORITATIVE: "非权威响应",
  UNEXPECTED_ANSWER: "应答不符", TRUST_UNAVAILABLE: "信任证书不可用", CERTIFICATE_INVALID: "证书校验失败",
  CERTIFICATE_EXPIRING: "即将到期", LISTENER_REVIEW: "登记偏差", UNREADY: "未就绪",
  REQUEST_FAILED: "请求失败", INVALID_RESPONSE: "响应无效", UNEXPECTED_SOURCE: "来源不符", STALE: "源数据过期",
};
const SERVICE_CHECK_NAMES = new Map([
  ["address", "地址解析"], ["tls_expiry", "证书有效期"], ["https", "HTTPS 检查"],
  ["liveness", "网关进程"], ["readiness", "上游就绪"], ["listener_registration", "监听登记"],
  ["respire_readiness", "Respire 就绪"],
]);
const serviceCheckName = name => SERVICE_CHECK_NAMES.get(name) ?? name.toUpperCase();
const serviceCheckResult = result => Object.hasOwn(SERVICE_CHECK_RESULTS, result) ? SERVICE_CHECK_RESULTS[result] : "未通过";

/* ── 角色/中枢/备份/采样文案 ── */
const ROLE_HEALTH_STATES = { FRESH: "新鲜", STALE: "已过期", CLOCK_SKEW: "时钟偏差", UNAVAILABLE: "不可用" };
const ROLE_PATHS = { lan: "LAN", tailnet: "Tailnet" };
const UNIT_SERVICE_NAMES = {
  "exec-host-01": "UM870 · PVE", "vm-code-01": "VM101 · 代码 Worker",
  "vm-browser-01": "VM102 · 浏览器 Worker",
};
const UNIT_SERVICE_STATES = { UP: "正常", HTTP_ERROR: "HTTP 异常", UNREACHABLE: "无法连接", UNKNOWN: "未知" };
const UNIT_ENDPOINT_NAMES = {
  "bot-01-lb-worker": "Bot 01 Worker",
  "bot-02-lb-worker": "Bot 02 Worker",
  "bot-03-lb-worker": "Bot 03 Worker",
  "bot-04-lb-worker": "Bot 04 Worker",
  "bot-05-pbs": "Bot 05 PBS",
  "bot-06-lb-worker": "Bot 06 Worker",
};
const UNIT_ENDPOINT_STATES = { UP: "正常", DOWN: "端点异常", UNAVAILABLE: "不可用" };
const UNIT_ENDPOINT_REASONS = {
  NOT_UNIT_LAN: "单位 LAN 不可用",
  TRANSPORT: "连接失败",
  TLS: "证书验证失败",
  HTTP_STATUS: "HTTP 状态异常",
  INVALID_RESPONSE: "响应无效",
  IDENTITY: "端点身份不匹配",
};
const DERP_RELAY_REGION_NAMES = { "900": "上海", "901": "北京" };
const DERP_RELAY_RESULTS = { PASS: "通过", FAILED: "失败", NOT_CONFIRMED: "未确认" };
const DERP_RELAY_MAP_STATES = { OK: "地图匹配", DRIFT: "地图有差异", UNAVAILABLE: "地图不可用" };
const RESPIRE_BACKUP_ARCHIVES = { VERIFIED: "已校验", OVERDUE: "已超期", INVALID: "校验失败", UNAVAILABLE: "不可用" };
const RESPIRE_BACKUP_RECOVERY = { SAME_ARCHIVE: "本份已恢复应用", OLDER_ARCHIVE: "仅旧归档已恢复应用", NOT_VERIFIED: "未核验" };
const SHADOW_HOST_NAMES = {
  "infra-ops-01": "运维 A", "infra-net-01": "网络 B", "exec-host-01": "UM870",
  "vm-code-01": "VM101", "vm-browser-01": "VM102",
};
const SHADOW_STATES = { ...ROLE_HEALTH_STATES, DEGRADED: "采样或配对不完整" };
const CONFIG_BACKUP_HOSTS = { "infra-ops-01": "运维中枢", "infra-net-01": "网络中枢" };
const LISTENER_INVENTORY_STATES = { PASS: "已对齐", REVIEW: "需核对", UNDETERMINED: "无法判定" };
const CONFIG_BACKUP_ATTEMPTS = { PASS: "成功", FAILED: "失败", UNKNOWN: "未知" };
const CONFIG_BACKUP_ARCHIVES = { VERIFIED: "归档已校验", OUTDATED: "清单已变更", MISSING: "归档缺失", INVALID: "归档不可用" };
const SHADOW_SAMPLE_STATES = { SAMPLED: "已采样", STALE: "样本过期", UNAVAILABLE: "采样不可用" };
const SHADOW_PAIR_STATES = { PAIRED: "已配对", UNPAIRED: "未配对", UNAVAILABLE: "配对不可用" };
const SHADOW_ROUTES = { local: "本机", ...ROLE_PATHS };
const SHADOW_REASONS = new Map(Object.entries({
  central_missing: "缺少 M6 样本", central_unreadable: "M6 样本读取失败",
  central_host_unavailable: "M6 暂无该节点样本", site_sample_unavailable: "缺少站内样本",
  sample_gap: "站内与 M6 样本时间相差过大", stale: "样本已过期",
  pair_mismatch: "样本配对信息不符", route_failed: "采样路径失败",
  clock_unverified: "采样时钟未核实", clock_error: "采样时钟异常",
  pve_observation_unavailable: "PVE 观测不可用", vm_observation_unavailable: "虚机观测不可用",
}));
const shadowReason = row => SHADOW_REASONS.get(row.reason) ?? SHADOW_REASONS.get(row.pair_reason);
const ROLE_UNIT_NAMES = {
  "nginx.service": "Nginx", "work-agent-dns-pilot.service": "DNS", "tailscaled.service": "Tailscale",
};
const ROLE_UNIT_STATES = { active: "运行中", inactive: "已停止", failed: "失败", transitioning: "切换中", unknown: "未知" };
const roleStateText = (state, age) => {
  const name = Object.hasOwn(ROLE_HEALTH_STATES, state) ? ROLE_HEALTH_STATES[state] : "不可用";
  return age == null ? name : name + " · " + fmtAge(age);
};
const INCIDENT_SOURCE_STATES = {
  FRESH: "新鲜", DUPLICATE: "重复样本", OUT_OF_ORDER: "样本顺序异常", STALE: "已过期",
  MISSING: "缺失", MALFORMED: "格式无效", UNREADABLE: "读取失败", CLOCK_SKEW: "时钟偏差",
  CAPACITY_LIMIT: "超出检查容量", UNKNOWN: "未知",
};
const INCIDENT_LEDGER_ERRORS = { MISSING: "尚无账本", UNREADABLE: "读取失败", MALFORMED: "格式无效" };
const incidentSourceText = source => {
  const name = INCIDENT_SOURCE_STATES[source?.status] ?? "未知";
  return source?.age_seconds == null ? name : name + " · " + fmtAge(source.age_seconds);
};
const incidentLedgerText = reading =>
  INCIDENT_LEDGER_ERRORS[reading.ledger_error] ?? roleStateText(reading.ledger_status, reading.age_seconds);
const incidentEndpointText = event =>
  event.check === "listener_registration" && Object.hasOwn(CONFIG_BACKUP_HOSTS, event.endpoint)
    ? CONFIG_BACKUP_HOSTS[event.endpoint] : event.endpoint;
const incidentEventTime = timestamp => new Date(timestamp * 1000).toLocaleString("zh-CN", { hour12: false });
const roleAttemptText = attempt => {
  if (!attempt) return "无记录";
  if (attempt.result === "FAILED") return "失败 · " + roleStateText(attempt.state, attempt.age_seconds);
  if (attempt.result === "PASS") return "成功 · " + roleStateText(attempt.state, attempt.age_seconds);
  return roleStateText(attempt.state, attempt.age_seconds);
};

/* Snapshot freshness is not a verdict on the resources in that snapshot.
 * These summaries consume the existing projected evidence only: no probe,
 * threshold change, remote action, or inference of unregistered coverage. */
const observation = (state, label, tone) => ({ state, label, tone });
const nonFreshObservation = reading => {
  const state = reading?.state || "UNAVAILABLE";
  if (state === "FRESH") return null;
  const label = HEALTH_STATE_TEXT[state] || ROLE_HEALTH_STATES[state] || "未核实";
  const tone = ["STALE", "DEGRADED", "CLOCK_SKEW"].includes(state) ? "warn" : "idle";
  return observation(state, label, tone);
};
const objectRows = value => value && typeof value === "object" && !Array.isArray(value) ? Object.values(value) : [];
/* Core and independently projected sibling samples have different lifetimes.
 * Deadline metadata is derived from the server's validated sibling timestamps,
 * not copied from core. Legacy siblings cannot outlive a retired core. */
const independentServiceSections = ["role_health", "unit_service_health", "listener_inventory"];
const expireServiceHealth = (reading, nowMs) => {
  if (!reading || reading.state === "DISABLED") return reading;
  const now = nowMs / 1000;
  const observed = reading.observed_at;
  const ttl = reading.ttl_seconds;
  const expireCore = reading.state === "FRESH" && Number.isFinite(now) &&
    Number.isFinite(observed) && observed > 0 && Number.isFinite(ttl) && ttl > 0 && now >= observed + ttl;
  let result = reading;
  if (expireCore) {
    result = { state: "STALE", observed_at: observed, age_seconds: Math.max(0, Math.floor(now - observed)),
      ttl_seconds: ttl };
    if (["a-ssh", "m6-ssh"].includes(reading.access_path)) result.access_path = reading.access_path;
    if (Object.hasOwn(reading, "section_valid_until_epoch"))
      result.section_valid_until_epoch = reading.section_valid_until_epoch;
  }
  const deadlines = reading.section_valid_until_epoch;
  const versioned = Object.hasOwn(reading, "section_valid_until_epoch");
  for (const key of independentServiceSections) {
    const section = reading[key];
    if (!section) continue;
    let projected = section;
    if (section.state === "FRESH") {
      const stampKey = key === "role_health" ? "published_at" : "observed_at";
      const stamp = section[stampKey];
      const deadline = deadlines?.[key];
      if (reading.access_path === "m6-ssh" || (versioned && (!Number.isFinite(deadline) ||
          deadline <= 0 || !Number.isFinite(stamp) || stamp <= 0 || !Number.isFinite(now)))) {
        projected = { state: "UNAVAILABLE" };
      } else if (!versioned && (expireCore || reading.state !== "FRESH")) {
        projected = { state: "UNAVAILABLE" };
      } else if (versioned && now >= deadline) {
        projected = { state: "STALE", [stampKey]: stamp, age_seconds: Math.max(0, Math.floor(now - stamp)) };
      }
    }
    if (projected !== section || expireCore) {
      if (result === reading) result = { ...reading };
      result[key] = projected;
    }
  }
  return result;
};
/* 现场网络设施层是后台预热产物(一次 20~25s), 缓存里留着旧样本时会仍以 FRESH
   返回。按自身 ttl_seconds 在本地即时降级, 不把过期现场当当前网络。 */
const expireNetworkLayer = (layer, nowMs) => {
  if (!layer || layer.state !== "FRESH") return layer;
  const observed = layer.observed_at;
  const ttl = layer.ttl_seconds;
  const now = nowMs / 1000;
  if (!Number.isFinite(observed) || observed <= 0 || !Number.isFinite(ttl) || ttl <= 0) return layer;
  if (now < observed + ttl) return layer;
  return { ...layer, state: "STALE", reason: "观测已过期（后台尚未刷新）",
           age_seconds: Math.max(0, Math.floor(now - observed)) };
};
const hasExactKeys = (value, expected) => value && typeof value === "object" && !Array.isArray(value) &&
  Object.keys(value).length === Object.keys(expected).length && Object.keys(expected).every(key => Object.hasOwn(value, key));
const passiveFleetCoverage = (snapshot, nowMs) => {
  const unknown = (state, label) => ({ state, label, counts: null, observedAt: null });
  const sample = snapshot?.passive_coverage;
  if (!sample) return unknown("UNAVAILABLE", "暂无覆盖样本");
  if (sample.schema !== "fleet.snapshot-coverage/v1" || sample.scope !== "PASSIVE_SNAPSHOT_COUNT_ONLY" ||
      sample.denominator_semantics !== "declared_hosts_not_required_probe_targets" ||
      sample.business_health !== "UNKNOWN" || sample.execution_authority !== false)
    return unknown("INVALID", "覆盖样本无效");
  if (sample.snapshot_state === "STALE") return unknown("STALE", "覆盖样本已过期");
  if (sample.snapshot_state === "INVALID") return unknown("INVALID", "覆盖样本无效");
  if (sample.snapshot_state !== "CURRENT" || snapshot.data_state !== "KNOWN")
    return unknown("UNAVAILABLE", "当前覆盖不可用");
  const now = nowMs / 1000;
  const observed = sample.observed_at_epoch;
  const expiry = sample.expires_at_epoch;
  const deadline = sample.counts_valid_until_epoch;
  const ttl = sample.ttl_seconds;
  if (deadline == null) return unknown("UNAVAILABLE", "覆盖时效未核实");
  if (![now, observed, expiry, deadline, ttl].every(Number.isFinite) || observed <= 0 ||
      observed !== snapshot.ts || observed > now || ttl <= 0 || ttl !== snapshot.stale_after_s ||
      expiry !== observed + ttl || deadline < observed || deadline > expiry)
    return unknown("INVALID", "覆盖样本时间无效");
  if (now >= deadline) return unknown("STALE", "覆盖计数已过期");
  const c = sample.coverage;
  const count = key => Number.isSafeInteger(c?.[key]) && c[key] >= 0;
  if (!["snapshot_host_count", "fresh_successful_observations", "fresh_successful_new_round",
        "fresh_successful_carried_forward", "fresh_attempt_count"].every(count) || c.snapshot_host_count < 1 || c.snapshot_host_count !== snapshot.host_count ||
      c.fresh_successful_observations > c.snapshot_host_count || c.fresh_attempt_count > c.snapshot_host_count ||
      c.fresh_successful_new_round + c.fresh_successful_carried_forward !== c.fresh_successful_observations)
    return unknown("INVALID", "覆盖计数不一致");
  const inventoryKeys = ["declared_host_count", "declared_hosts_in_snapshot", "declared_missing_count", "unexpected_snapshot_count"];
  if (sample.inventory_state === "DECLARED") {
    if (!inventoryKeys.every(count) || c.declared_host_count < 1 ||
        c.declared_hosts_in_snapshot + c.declared_missing_count !== c.declared_host_count ||
        c.declared_hosts_in_snapshot + c.unexpected_snapshot_count !== c.snapshot_host_count)
      return unknown("INVALID", "登记覆盖不一致");
  } else if (sample.inventory_state !== "UNKNOWN" || !inventoryKeys.every(key => c?.[key] === null)) {
    return unknown("INVALID", "登记覆盖未核实");
  }
  return { state: "CURRENT", label: "当前被动观测", counts: c, observedAt: observed };
};
const serviceObservationSummary = reading => {
  const unavailable = nonFreshObservation(reading);
  if (unavailable) return unavailable;
  const rows = objectRows(reading.endpoints);
  const coverage = reading.coverage;
  const validCounts = coverage?.provenance === "inventory_lifecycle" &&
    ["expected_active", "observed_unique", "missing_count", "unexpected_count", "retired_count"]
      .every(key => Number.isInteger(coverage[key]) && coverage[key] >= 0) &&
    coverage.observed_unique === rows.length &&
    coverage.expected_active + coverage.retired_count >= 1 &&
    coverage.expected_active + coverage.retired_count <= 256 &&
    coverage.missing_count <= coverage.expected_active &&
    coverage.unexpected_count <= coverage.observed_unique &&
    coverage.expected_active - coverage.missing_count === rows.length - coverage.unexpected_count;
  const complete = validCounts && coverage.state === "COMPLETE" &&
    coverage.missing_count === 0 && coverage.unexpected_count === 0;
  if (!rows.length && complete && coverage.expected_active === 0 && coverage.retired_count > 0)
    return observation("RETIRED", "登记探针均已退役", "idle");
  if (!rows.length && !validCounts && Number.isInteger(reading.retired_count) && reading.retired_count > 0)
    return observation("UNCONFIRMED", "探针退役 · 覆盖未核实", "idle");
  const passed = rows.filter(row => row?.status === "PASS").length;
  const incomplete = reading.summary_available === false || reading.access_path === "m6-ssh" || reading.access_path === "a-ssh";
  const suffix = incomplete ? " · 降级入口" : "";
  if (validCounts && coverage.state === "PARTIAL")
    return observation("OBSERVED", `${passed}/${coverage.expected_active} 已观测通过 · 缺测 ${coverage.missing_count}${suffix}`, "warn");
  if (!complete)
    return observation("UNCONFIRMED", `${passed}/${rows.length} 样本通过 · 覆盖未核实${suffix}`, "warn");
  return observation("OBSERVED", `${passed}/${coverage.expected_active} 已观测通过${suffix}`,
    passed === rows.length && !incomplete ? "ok" : "warn");
};
const roleObservationSummary = reading => {
  const unavailable = nonFreshObservation(reading);
  if (unavailable) return unavailable;
  const ops = reading.roles?.["infra-ops-01"];
  const net = reading.roles?.["infra-net-01"];
  const units = objectRows(net?.units);
  const opsObserved = ops?.state === "FRESH" &&
    ["cpu_used_pct", "mem_used_pct", "disk_used_pct"].every(key => Number.isFinite(ops.metrics?.[key]));
  const netObserved = net?.last_successful_sample?.state === "FRESH" && net?.latest_attempt?.state === "FRESH" &&
    net?.latest_attempt?.result === "PASS" && Object.hasOwn(ROLE_PATHS, net.current_path) &&
    net.clock_synchronized === true && hasExactKeys(net.units, ROLE_UNIT_NAMES) &&
    units.every(state => state === "active");
  return observation("OBSERVED", opsObserved && netObserved ? "双角色当前观测齐全" : "角色证据不完整或异常",
    opsObserved && netObserved ? "ok" : "warn");
};
const configBackupObservationSummary = reading => {
  const unavailable = nonFreshObservation(reading);
  if (unavailable) return unavailable;
  const rows = objectRows(reading.hosts);
  if (!rows.length) return observation("UNAVAILABLE", "无备份样本", "idle");
  const verified = rows.filter(row => row?.attempt === "PASS" && row.archive === "VERIFIED" && row.late === false).length;
  const all = verified === rows.length && hasExactKeys(reading.hosts, CONFIG_BACKUP_HOSTS);
  return observation("OBSERVED", `${verified}/${rows.length} 最近尝试与归档正常`, all ? "ok" : "warn");
};
const unitServiceObservationSummary = reading => {
  const unavailable = nonFreshObservation(reading);
  if (unavailable) return unavailable;
  const rows = objectRows(reading.hosts);
  if (!rows.length) return observation("UNAVAILABLE", "无应用样本", "idle");
  const up = rows.filter(row => row?.state === "UP").length;
  const all = up === rows.length && hasExactKeys(reading.hosts, UNIT_SERVICE_NAMES);
  return observation("OBSERVED", `${up}/${rows.length} 已观测正常`, all ? "ok" : "warn");
};
const unitEndpointObservationSummary = (reading, alerts) => {
  const unavailable = nonFreshObservation(reading);
  if (unavailable) return unavailable;
  const rows = objectRows(reading.endpoints);
  if (!rows.length) return observation("UNAVAILABLE", "无端点样本", "idle");
  const up = rows.filter(row => row?.state === "UP").length;
  const alertsCurrent = alerts?.state === "FRESH" && Array.isArray(alerts.firing);
  const all = up === rows.length && hasExactKeys(reading.endpoints, UNIT_ENDPOINT_NAMES) &&
    alertsCurrent && alerts.firing.length === 0;
  return observation("OBSERVED", `${up}/${rows.length} 已观测端点正常`, all ? "ok" : "warn");
};
const incidentObservationSummary = reading => {
  const count = reading?.counts?.open_service;
  const countValid = Number.isInteger(count) && count >= 0;
  const current = reading?.ledger_status === "FRESH" && reading?.source?.status === "FRESH" &&
    reading?.counts?.open_source === 0 && countValid;
  if (current)
    return observation("OBSERVED", count > 0 ? `${count} 条未恢复` : "当前账本无未恢复", count > 0 ? "warn" : "ok");
  return observation("UNCONFIRMED", countValid && count > 0 ? `上次 ${count} 条未恢复 · 待复核` : "事件状态未核实", "warn");
};

/* ── 观测语义（新鲜度 / 来源 / 结果 / 沿用 / 失败原因） ── */
const observationText = h => {
  const source = h.observation_source || {};
  const when = h.observation_age_s == null ? "未知" : fmtAge(h.observation_age_s);
  return `样本 ${when} · 来源 ${source.collector || "?"}/${source.transport || "unknown"} · 结果 ${h.observation_result || "unknown"}${h.carried_forward ? " · 沿用" : ""}`;
};
const observationSummary = h => (h.observation_age_s == null ? "无样本" : "样本 " + fmtAge(h.observation_age_s));
const observationSourceText = h => {
  const source = h.observation_source || {};
  return `${source.collector || "?"} / ${TRANSPORT_TEXT[source.transport] || source.transport || "未知通道"}`;
};
const observationResultText = h => OBS_RESULT_TEXT[h.observation_result] || h.observation_result || "未知";

/* ECharts HTML tooltip 不经过 Vue 的文本转义；所有元数据统一转义后插入。 */
const escapeHtml = value => String(value ?? "").replace(/[&<>"']/g, ch => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
})[ch]);

/* 拓扑 tooltip —— 有边模式(scatter)与无边模式(treemap)共用同一个 formatter。
 * 'node' 保留给既有命名合同测试；treemap 的 dataType 天然就是 'node'。
 * 转义次数与字段顺序是合同的一部分，不要改动。 */
const topoTooltipFormatter = () => p => {
  if (p.dataType !== "node" && p.dataType !== "scatter") return "";
  const n = p.data?.meta;
  if (!n) return "";
  return `<b>${escapeHtml(n.name)}</b><br>${escapeHtml(n.access_name || n.id)} · ID ${escapeHtml(n.id)}` +
    `<br>${escapeHtml(n.zone)} · ${escapeHtml(n.tier)} · ${escapeHtml(n.role)}` +
    `<br>状态: ${escapeHtml(statusName(n.status))}${n.on_tailnet ? " · tailnet" : ""}` +
    `<br>${escapeHtml(observationText(n))}<br>尝试: ${fmtAge(n.attempt_age_s)}` +
    `<br>流量: ↓${fmtK(n.peer_rx / 1024)} ↑${fmtK(n.peer_tx / 1024)} KB`;
};

const ENROLLMENT_RECEIPT_FRESH_MS = 11 * 60 * 1000;
const ENROLLMENT_UTC = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)$/;
const enrollmentTimestamp = value => typeof value === "string" && ENROLLMENT_UTC.test(value)
  ? Date.parse(value) : NaN;

function summarizeEnrollmentReceipts(sample, now) {
  if (sample?.status === "unavailable") return { label: "暂不可用" };
  if (sample?.status !== "ok") return { label: "样本无效" };

  const checkedAt = enrollmentTimestamp(sample.checked_at);
  const latestAt = sample.latest_received_at === null ? null : enrollmentTimestamp(sample.latest_received_at);
  const total = sample.received_total;
  if (!Number.isFinite(checkedAt) || checkedAt > now || !Number.isSafeInteger(total) || total < 0 ||
      total > 2147483647 || (total === 0) !== (latestAt === null) ||
      (latestAt !== null && (!Number.isFinite(latestAt) || latestAt > checkedAt))) {
    return { label: "样本无效" };
  }
  const expiresAt = checkedAt + ENROLLMENT_RECEIPT_FRESH_MS;
  if (now >= expiresAt) return { label: "样本已过期" };
  return { total, expiresAt, latestAge: latestAt === null ? null : (now - latestAt) / 1000 };
}


const TASK_HUB_FRESH_SECONDS = 11 * 60;
const TASK_HUB_QUEUE = { NOT_INITIALIZED: "尚未初始化", PRESENT: "已存在", UNVERIFIED: "待核实" };
const TASK_HUB_DISPATCHER = {
  NOT_OBSERVED: "未观测到", PROCESS_OBSERVED: "已观测到", MULTIPLE: "观测到多个进程", UNVERIFIED: "待核实",
};
const TASK_HUB_TICK_LABELS = {
  STALE: "心跳样本已过期", NOT_RUNNING: "心跳任务未运行", UNVERIFIED: "心跳待核实",
};

const RESILIENCE_ARCHIVE_LABELS = {
  VERIFIED: "密文摘要一致", DIGEST: "密文摘要不符", MISSING: "归档缺失",
  IDENTITY: "NAS 身份校验失败", METADATA: "归档元数据异常",
  READ: "归档读取失败", TRANSPORT: "NAS 无法连接",
};
const RESILIENCE_PARENT_LABELS = {
  VERIFIED: "可达", TIMEOUT: "连接超时", ROUTE: "单位有线链路不可用",
  CONNECT_DENIED: "代理拒绝连接", CONNECT_FAILED: "代理连接失败",
  TLS_FAILED: "TLS 校验失败", HTTP_FAILED: "控制面响应异常",
};

function resilienceOverviewRow(kind, sample, now) {
  const network = kind === "network";
  const title = network ? "M4 控制面代理" : "NAS 归档完整性";
  const unavailable = { title, tone: "UNAVAILABLE", summary: "暂无有效读数", rows: [] };
  if (sample?.schema !== 1 || sample.observer !== "unit-mac-03") return unavailable;
  if (!network && sample.archive !== "studio-model-minicpm5") return unavailable;
  const stamp = sample.observed_at;
  if (!Number.isFinite(stamp) || stamp <= 0 || stamp * 1000 > now) return unavailable;
  const expiresAt = (stamp + (network ? 660 : 30 * 3600)) * 1000;
  if (sample.state === "STALE" || now >= expiresAt) {
    return { ...unavailable, tone: "STALE", summary: "样本已过期", observedAt: stamp };
  }
  const timing = { title, observedAt: stamp, expiresAt };
  if (!network) {
    if (typeof sample.state !== "string" || !Object.hasOwn(RESILIENCE_ARCHIVE_LABELS, sample.state)) return unavailable;
    const ok = sample.state === "VERIFIED";
    return { ...timing, tone: ok ? "FRESH" : "DEGRADED", summary: "MiniCPM5",
      rows: [{ name: "NAS 加密归档", ok, label: RESILIENCE_ARCHIVE_LABELS[sample.state] }] };
  }
  if (sample.state !== "FRESH") return unavailable;
  const parents = [["primary", "UM870 · 主代理"], ["standby", "A · 备用代理"]];
  if (Object.keys(sample.parents ?? {}).length !== parents.length || !parents.every(([key]) => {
    const result = sample.parents[key];
    return Object.hasOwn(sample.parents, key) && typeof result === "string"
      && Object.hasOwn(RESILIENCE_PARENT_LABELS, result);
  })) {
    return unavailable;
  }
  const rows = parents.map(([key, name]) => ({
    name, ok: sample.parents[key] === "VERIFIED", label: RESILIENCE_PARENT_LABELS[sample.parents[key]],
  }));
  return { ...timing, rows, tone: rows.every(row => row.ok) ? "FRESH" : "DEGRADED", summary: "单位有线观测" };
}

function taskHubSampleWindow(sample, now) {
  const stamp = sample?.observed_at;
  if (!Number.isSafeInteger(stamp) || stamp <= 0 || stamp * 1000 > now) return { label: "样本无效" };
  const expiresAt = (stamp + TASK_HUB_FRESH_SECONDS) * 1000;
  return now >= expiresAt ? { label: "样本已过期" } : { expiresAt };
}

function taskHubResidentScheduler(sample) {
  if (!sample || typeof sample !== "object" || Array.isArray(sample)) return;
  const { state, elapsed_seconds: elapsed } = sample;
  const labels = {
    OVERDUE: "Resident 作业超时",
    RUNNING: "Resident 作业运行中",
    IDLE: "Resident 作业空闲",
    UNVERIFIED: "Resident 作业待核实",
  };
  if (typeof state !== "string" || !Object.hasOwn(labels, state)) return;
  const active = state === "OVERDUE" || state === "RUNNING";
  if (active ? !Number.isSafeInteger(elapsed) || elapsed < 0 : elapsed !== null) return;
  if (!active) return { label: labels[state], duration: null, overdue: false };

  const hours = Math.floor(elapsed / 3600);
  const minutes = Math.floor((elapsed % 3600) / 60);
  const duration = hours > 0 ? `${hours} 小时 ${minutes} 分钟`
    : minutes > 0 ? `${minutes} 分钟` : `${elapsed} 秒`;
  return { label: labels[state], duration, overdue: state === "OVERDUE" };
}

function taskHubReadiness(sample, now) {
  if (sample?.status === "transport_unavailable") return { label: "暂不可用" };
  if (sample?.status === "unverified") return { label: "待核实" };
  if (sample?.status !== "observed" || sample.source !== "control-01" ||
      sample.schema !== "work-agent.task-hub-readiness/v1" ||
      typeof sample.resident_queue !== "string" || !Object.hasOwn(TASK_HUB_QUEUE, sample.resident_queue) ||
      typeof sample.resident_dispatcher !== "string" || !Object.hasOwn(TASK_HUB_DISPATCHER, sample.resident_dispatcher)) {
    return { label: "样本无效" };
  }
  const observation = taskHubSampleWindow(sample, now);
  if (observation.label) return observation;

  const fields = {
    expiresAt: observation.expiresAt,
    queue: TASK_HUB_QUEUE[sample.resident_queue],
    dispatcher: TASK_HUB_DISPATCHER[sample.resident_dispatcher],
    scheduler: taskHubResidentScheduler(sample.resident_scheduler),
  };
  if (typeof sample.agent_ticks === "string" && Object.hasOwn(TASK_HUB_TICK_LABELS, sample.agent_ticks)) {
    return { ...fields, heartbeat: TASK_HUB_TICK_LABELS[sample.agent_ticks] };
  }

  const tick = sample.last_tick;
  const fresh = sample.agent_ticks === "FRESH";
  if ((!fresh && sample.agent_ticks !== "DEGRADED") || !tick ||
      ![tick.sample_at, tick.agents, tick.ok, tick.failed].every(Number.isSafeInteger) ||
      tick.sample_at <= 0 || tick.sample_at > sample.observed_at ||
      tick.agents <= 0 || tick.agents > 1000 || tick.ok < 0 || tick.failed < 0 ||
      tick.ok + tick.failed !== tick.agents || fresh !== (tick.failed === 0)) {
    return { label: "样本无效" };
  }
  const heartbeatExpiry = (tick.sample_at + TASK_HUB_FRESH_SECONDS) * 1000;
  if (now >= heartbeatExpiry) return { ...fields, heartbeat: "心跳样本已过期" };
  const failures = tick.failed ? ` · ${tick.failed} 个失败` : "";
  return {
    ...fields,
    expiresAt: Math.min(fields.expiresAt, heartbeatExpiry),
    heartbeat: `心跳 ${tick.ok}/${tick.agents} 正常${failures}`,
  };
}

function taskHubRefresh(sample, now) {
  if (sample?.owner !== "control-01") return { label: "样本无效" };
  if (sample.status === "unverified" && sample.observed_at == null) return { label: "待核实" };
  if (sample.status !== "blocked" && sample.status !== "unverified") return { label: "样本无效" };
  const observation = taskHubSampleWindow(sample, now);
  if (observation.label) return observation;

  const matrixReasons = {
    SOURCE_MISSING: "Matrix 文件缺失",
    SOURCE_EMPTY: "Matrix 文件为空",
    SOURCE_IDENTITY_REJECTED: "Matrix 文件身份校验失败",
    SOURCE_UNVERIFIED: "Matrix 来源待核实",
    BINDING_UNVERIFIED: "Matrix 配置绑定待核实",
  };
  const logReasons = {
    FALSE_SUCCESS_RECENT: "日志误报成功",
    FALSE_SUCCESS_STALE: "历史日志误报成功",
    ZERO_UPDATE_UNEXPLAINED: "零项更新原因待核实",
  };
  const matrixState = sample.matrix?.state;
  const logState = sample.log?.state;
  const exit = sample.launchd?.last_exit_code;
  const reasons = [
    Object.hasOwn(matrixReasons, matrixState) ? matrixReasons[matrixState] : null,
    sample.uv === "DEPENDENCY_UNAVAILABLE" ? "uv 依赖不可用" : null,
    sample.launchd?.state_root === "NOT_EXPLICIT" ? "写入根目录未显式配置" : null,
    sample.launchd?.state_root === "DIFFERENT_EXPLICIT" ? "写入根目录与声明不符" : null,
    Object.hasOwn(logReasons, logState) ? logReasons[logState] : null,
    Number.isSafeInteger(exit) && exit !== 0 ? `最近退出码 ${exit}` : null,
  ].filter(Boolean);
  return { ...observation, label: sample.status === "blocked" ? "受阻" : "待核实", details: reasons.join(" · ") };
}

createApp({
  setup() {
    /* ── 状态 ── */
    const tab = ref("overview")

  /* ── 运维中枢（tab=center）── */
  const center = ref({ dataState: "UNKNOWN", guards: null });
  const centerState = ref(center.value);
  let centerRequestId = 0;
  let centerAppliedRequestId = 0;
  const centerInFlight = ref(0);
  let centerCalls = 0;
  const centerFreshnessClock = ref(Date.now());
  const centerLoading = ref(false);
  const centerHealth = ref(null);
  const centerBackup = ref(null);
  const firingDetail = ref([]);
  const firingDetailUnavailable = ref(false);
  const centerTs = ref(0);
  const centerSampleAt = ref(0);
  const centerAge = computed(() => {
    if (!centerTs.value) return "—";
    const s = Math.max(0, Math.round(centerFreshnessClock.value / 1000 - centerTs.value));
    return s < 90 ? s + "s 前" : Math.round(s / 60) + "m 前";
  });
  let centerFreshnessTimer = null;
  const guardBadCount = computed(() =>
    (center.value.guards || []).filter(g => g.running === false).length);
  const guardUnknownCount = computed(() =>
    (center.value.guards || []).filter(g => g.running === null || g.running === undefined).length);
  const productEntriesStale = computed(() => (Number.isFinite(center.value.productEntriesReceivedAt) && centerFreshnessClock.value - center.value.productEntriesReceivedAt > 30000) || (Array.isArray(center.value.productEntries) && center.value.productEntries.some(entry => entry.probe.state === "KNOWN" && (!Number.isFinite(entry.probe.observed_at) || centerFreshnessClock.value / 1000 - entry.probe.observed_at > (entry.stale_after_s || 60)))));
  const entryProbeNote = entry => {
    if (entry.probe.state !== "KNOWN") return "入口/探测 " + entry.probe.state;
    if (productEntriesStale.value) return "观测过期 · 仅作历史参考";
    return entry.probe.reason === "auth_required" ? "端点需认证；应用健康未验证" : "端点响应；不代表完整健康";
  };
  const productEntryGroups = computed(() => {
    const entries = center.value.productEntries;
    if (!Array.isArray(entries)) return null;
    return {
      fleetOps: entries.filter(entry => entry.domain === "fleet-ops" && ["hawkui", "swiftbar"].includes(entry.id)),
      monitoring: entries.filter(entry => ["grafana-local", "prometheus", "alertmanager", "loki"].includes(entry.id)),
      governance: entries.filter(entry => entry.domain === "project-governance"),
      unverified: entries.filter(entry => entry.id === "fleet-hub"),
    };
  });

  function fmtChangeTs(iso) {
    if (!iso) return "—";
    try {
      const d = new Date(iso);
      return d.toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false });
    } catch { return "—"; }
  }

  async function loadCenter() {
    const requestId = ++centerRequestId;
    centerInFlight.value += 1;
    centerCalls += 1;
    centerLoading.value = true;
    const priorCenterTs = centerTs.value;
    const json = async path => {
      const controller = typeof AbortController === "undefined" ? null : new AbortController();
      const timeout = controller ? setTimeout(() => controller.abort(), 8000) : null;
      try {
        const response = await fetch(path, { cache: "no-store", ...(controller ? { signal: controller.signal } : {}) });
        let data = null;
        try { data = await response.json(); } catch { return { ok: false, data: null }; }
        return { ok: response.ok, data };
      } catch {
        return { ok: false, data: null };
      } finally {
        if (timeout !== null) clearTimeout(timeout);
      }
    };
    try {
      const [cRes, hRes, fRes, chRes, bRes, entriesRes] = await Promise.all([
        json("/api/ops-center"),
        json("/api/ops-health"),
        json("/api/ops-firing"),
        json("/api/ops-changes"),
        json("/api/ops-backup"),
        json("/api/product/entries"),
      ]);

      if (requestId < centerAppliedRequestId) return;
      centerAppliedRequestId = requestId;
      const priorCenter = center.value;
      const validProvider = (value, collection, rowFields, allowStringRows = false) => value && typeof value === "object"
        && ["NORMAL", "DEGRADED", "UNKNOWN"].includes(value.state)
        && (value.state !== "UNKNOWN" || value[collection] === null || Array.isArray(value[collection]))
        && (value.state !== "NORMAL" || Number.isFinite(value.total) && Array.isArray(value[collection]))
        && Array.isArray(value[collection]) && value[collection].every(row => allowStringRows ? typeof row === "string" : row && typeof row === "object" && rowFields.every(field => typeof row[field] === "string" || row[field] === null));
      const centerShapeValid = cRes.ok && cRes.data && typeof cRes.data === "object"
        && validProvider(cRes.data.prometheus, "down", ["instance", "url"])
        && validProvider(cRes.data.rules, "firing", ["name", "state", "query", "type"]) && Array.isArray(cRes.data.rules.errors)
        && validProvider(cRes.data.services, "down", [], true)
        && (cRes.data.services.state !== "NORMAL" || Number.isInteger(cRes.data.services.up) && cRes.data.services.down.length + cRes.data.services.up === cRes.data.services.total)
        && Array.isArray(cRes.data.guards) && cRes.data.guards.every(guard => guard && typeof guard.label === "string" && [true, false, null].includes(guard.running));
      center.value = {
        ...(centerShapeValid ? cRes.data : { ...priorCenter, dataState: "UNKNOWN", prometheus: null, rules: null, services: null }),
        ts: Number.isFinite(cRes.data?.ts) ? cRes.data.ts : (priorCenter.ts ?? null),
        lastSuccessfulCenter: centerShapeValid ? cRes.data : priorCenter.lastSuccessfulCenter,
        changes: chRes.ok && Array.isArray(chRes.data?.recent) ? chRes.data : null,
        centerBackup: bRes.ok && bRes.data?.primary && bRes.data?.backup ? bRes.data : null,
        dataState: centerShapeValid ? "KNOWN" : "UNKNOWN",
        dataError: centerShapeValid ? null : "中枢数据不可用",
        // 失败路径必须取「此刻最新已应用」的成功时间戳, 而不是请求开始时的快照:
        // A 成功已应用后 B 才失败时, 用请求开始时的旧值会把最近成功记录抹成"尚无成功读取"。
        lastSuccessfulCenterTs: centerShapeValid && Number.isFinite(cRes.data?.ts) ? cRes.data.ts : (centerTs.value || priorCenterTs),
        productEntries: entriesRes.ok && entriesRes.data?.schema_version === 1 && entriesRes.data?.state === "KNOWN" && Array.isArray(entriesRes.data.entries)
          ? entriesRes.data.entries.filter(entry => entry && typeof entry.id === "string" && typeof entry.domain === "string" && ["fleet-ops", "project-governance"].includes(entry.domain) && (entry.access === "desktop" ? entry.href === null && entry.probe?.state === "UNKNOWN" : typeof entry.href === "string" && entry.href.length < 512 && !/[\r\n]/.test(entry.href)) && entry.probe && ["KNOWN", "UNKNOWN", "STALE", "UNAVAILABLE", "NOT_CONFIGURED"].includes(entry.probe.state) && (entry.probe.state !== "KNOWN" || Number.isFinite(entry.probe.observed_at))) : null,
        productEntriesState: entriesRes.ok ? entriesRes.data?.state || "UNKNOWN" : "UNKNOWN",
      };
      const validatedDeps = hRes.ok && hRes.data && hRes.data.deps && typeof hRes.data.deps === "object" ? hRes.data.deps : null;
      if (entriesRes.ok && entriesRes.data?.state === "KNOWN" && Array.isArray(entriesRes.data.entries)) {
        center.value.productEntries = entriesRes.data.entries;
        center.value.productEntriesState = "KNOWN";
      } else {
        center.value.productEntries = null;
        center.value.productEntriesState = entriesRes.ok ? entriesRes.data?.state || "UNKNOWN" : "UNKNOWN";
      }
      center.value.productEntriesReceivedAt = Date.now();
      centerHealth.value = validatedDeps;
      firingDetail.value = cRes.ok && cRes.data?.firing_details?.state === "KNOWN" && Array.isArray(cRes.data?.firing_details?.items)
        ? cRes.data.firing_details.items.flatMap(item => Array.isArray(item.alerts) ? item.alerts.map(alert => ({...alert, rule: item.rule})) : [{rule: item.rule, activeAt: item.activeAt}])
        : fRes.ok && Array.isArray(fRes.data?.firing) ? fRes.data.firing : [];
      firingDetailUnavailable.value = !cRes.ok || cRes.data?.firing_details?.state !== "KNOWN";
      if (centerShapeValid && Number.isFinite(cRes.data?.ts)) { centerTs.value = cRes.data.ts; centerSampleAt.value = Date.now(); }
    } catch (e) {
      console.error("loadCenter failed", e);
    } finally {
      centerInFlight.value -= 1;
      if (centerInFlight.value === 0) centerLoading.value = false;
    }
  }
  let centerTimer = null;
  function syncCenterPolling() {
    clearInterval(centerTimer);
    if (tab.value === "center") loadCenter();
    centerTimer = setInterval(() => { if (tab.value === "center") loadCenter(); }, 30000);
  }
  watch(tab, syncCenterPolling);
;
    const group = ref("none");
    const wsOk = ref(false);
    const stale = ref(true);
    const dataState = ref("UNKNOWN");
    const age = ref(null);
    const fleetStaleAfter = ref(900);
    const fleetSnapshotAt = ref(null);
    const fleetSnapshotAge = ref(null);
    const freshnessClock = ref(Date.now());
    const coverageSnapshot = ref(null);
    const fleetCoverage = computed(() => passiveFleetCoverage(coverageSnapshot.value, freshnessClock.value));
    const collectorName = ref("");
    const serviceHealth = ref(null);
    const serviceHealthClock = ref(Date.now());
    const hosts = ref([]);
    const deviceDiscoveryClock = ref(0);
    const deviceDiscovery = computed(() => {
      const sample = hosts.value.find(host => host.id === "infra-ops-01")?.tailnet_device_discovery;
      if (!sample || sample.source !== "infra-ops-01" || sample.scope !== "tailnet_device_discovery") return null;
      const now = Math.max(Date.now(), deviceDiscoveryClock.value);
      const expires = Date.parse(sample.fresh_until);
      const observed = Date.parse(sample.last_success_at);
      const elapsed = Number.isFinite(observed) ? Math.max(0, (now - observed) / 1000) : null;
      const status = sample.status === "ok" && (!Number.isFinite(expires) || expires <= now) ? "stale" : sample.status;
      const labels = { ok: "样本有效", stale: "样本已过期", error: "读取失败", unavailable: "暂未取得样本", invalid: "样本无效" };
      const keys = ["present", "inventory_clue", "server_candidate", "mobile_endpoint", "identity_conflict"];
      const counts = status === "ok" && keys.every(key => Number.isInteger(sample.counts?.[key]) && sample.counts[key] >= 0)
        ? sample.counts : null;
      const receipts = Object.hasOwn(sample, "enrollment_receipts")
        ? summarizeEnrollmentReceipts(sample.enrollment_receipts, now)
        : null;
      const deadline = Math.min(status === "ok" ? expires : Infinity, receipts?.expiresAt ?? Infinity);
      return { status, label: labels[status] || "状态未知", counts, elapsed, receipts,
        expiresAt: Number.isFinite(deadline) ? deadline : null };
    });
    watch(() => deviceDiscovery.value?.expiresAt, (expiresAt, _, onCleanup) => {
      if (expiresAt == null) return;
      const timer = setTimeout(() => { deviceDiscoveryClock.value = expiresAt; }, Math.max(0, expiresAt - Date.now()));
      onCleanup(() => clearTimeout(timer));
    });

    const resilienceClock = ref(0);
    const resilienceOverview = computed(() => {
      const m4 = hosts.value.find(host => host.id === "unit-mac-03");
      const nas = hosts.value.find(host => host.id === "unit-nas-01");
      const now = Math.max(Date.now(), resilienceClock.value);
      const rows = [];
      if (m4) rows.push(resilienceOverviewRow("network", m4.tailnet_controlplane_parents, now));
      if (nas) rows.push(resilienceOverviewRow("archive", nas.model_archive_integrity, now));
      return rows;
    });
    watch(() => Math.min(...resilienceOverview.value.map(row => row.expiresAt ?? Infinity)),
      (expiresAt, _, onCleanup) => {
        if (!Number.isFinite(expiresAt)) return;
        const timer = setTimeout(() => { resilienceClock.value = expiresAt; }, Math.max(0, Math.ceil(expiresAt - Date.now())));
        onCleanup(() => clearTimeout(timer));
      });

    const taskHubClock = ref(0);
    const taskHub = computed(() => {
      const host = hosts.value.find(host => host.id === "control-01");
      if (host?.task_hub_readiness == null && host?.omo_health_refresh == null) return null;
      const now = Math.max(Date.now(), taskHubClock.value);
      const readiness = host.task_hub_readiness == null ? null : taskHubReadiness(host.task_hub_readiness, now);
      const refresh = host.omo_health_refresh == null ? null : taskHubRefresh(host.omo_health_refresh, now);
      const deadline = Math.min(readiness?.expiresAt ?? Infinity, refresh?.expiresAt ?? Infinity);
      return { readiness, refresh, expiresAt: Number.isFinite(deadline) ? deadline : null };
    });
    watch(() => taskHub.value?.expiresAt, (expiresAt, _, onCleanup) => {
      if (expiresAt == null) return;
      const timer = setTimeout(() => { taskHubClock.value = expiresAt; }, Math.max(0, expiresAt - Date.now()));
      onCleanup(() => clearTimeout(timer));
    });
    const nodeTypeLabels = ref({});
    const customAlerts = ref([]);
    const fleetAlerts = ref({});
    const thresholds = ref([]);
    const detail = ref(null);
    const detailRange = ref(24);
    const detailRanges = [{ hours: 6, label: "6 小时" }, { hours: 24, label: "24 小时" }, { hours: 48, label: "48 小时" }];
    const historyNote = ref("");
    const obsOpen = ref(false);
    const fleetTrend = ref(null);
    const fleetTrendState = ref("idle");
    const topoSelected = ref(null);
    const filter = reactive({ tier: "", zone: "", status: "", nodeType: "all", q: "" });
    const exec = reactive({ host: "", command: "", token: "", result: null, busy: false });
    const execPreview = ref(null);
    const execEnabled = ref(null);
    /* 阈值: 面板不再自持一份阈值表 —— 编辑的是 hub 的 config/thresholds.toml 的分组 */
    const thGroups = ref([]);
    const thBusy = ref(false);
    const thMsg = ref("");
    const thMetrics = Object.keys(METRIC_NAMES);
    /* 现场网络设施层(只读): 采集中枢现场发现, 与机器清单交叉核对 */
    const netLayer = ref(null);
    const charts = {};
    const chartEls = reactive({});
    let fleetChart = null, topoChart = null, ws = null, wsTimer = null, topoTimer = null;
    let previewTimer = null, fleetTimer = null;

    /* ── 服务健康派生（观测链路明细，抽屉用） ── */
    const unitServiceHealth = computed(() => serviceHealth.value?.unit_service_health);
    const unitEndpointHealth = computed(() => {
      const snapshot = serviceHealth.value;
      if (!snapshot || snapshot.state === "DISABLED") return null;
      return (snapshot.access_path !== "m6-ssh" && snapshot.unit_endpoint_health) || { state: "UNAVAILABLE" };
    });
    const x99Endpoint = computed(() => serviceHealth.value?.x99_pve_endpoint);
    const x99Storage = computed(() => serviceHealth.value?.x99_storage);
    const x99DriveNames = {
      system: "512 GB 系统 NVMe",
      "mirror-1": "3 TB 镜像候选盘 1",
      "mirror-2": "3 TB 镜像候选盘 2",
      archive: "14 TB 归档候选盘",
      "nvme-quarantine": "1 TB 隔离 NVMe",
    };
    const x99DriveCounters = {
      pending: "待定扇区", reallocated: "重映射扇区", uncorrectable: "不可修复扇区", media_errors: "介质错误",
    };
    const x99TestNames = { short: "短测", extended: "长测" };
    const x99TestStates = {
      passed: "通过", running: "进行中", failed_or_interrupted: "失败或中断", not_recorded: "无记录",
    };
    const x99StorageTone = computed(() => {
      const reading = x99Storage.value;
      if (reading?.state !== "FRESH") return reading?.state;
      return Object.values(reading.drives).some(row =>
        row.collection !== "SAMPLED" || row.smart_passed === false || row.test === "failed_or_interrupted"
        || Object.keys(x99DriveCounters).some(field => row[field] > 0)) ? "DEGRADED" : "FRESH";
    });
    const x99Reasons = {
      VERIFIED: "HTTPS 身份与匿名认证响应正常",
      IDENTITY: "证书指纹不匹配",
      TLS: "TLS 连接或证书校验失败",
      TRANSPORT: "有线连接失败",
      HTTP_PROTOCOL: "HTTP 响应无法解析",
      HTTP_STATUS: "HTTP 状态异常",
    };
    const unitEndpointAlerts = computed(() => {
      const snapshot = serviceHealth.value;
      return (snapshot?.access_path !== "m6-ssh" && snapshot?.unit_endpoint_alerts) || { state: "UNAVAILABLE" };
    });
    const configBackup = computed(() => serviceHealth.value?.config_backup);
    const respireBackup = computed(() => {
      const snapshot = serviceHealth.value;
      if (!snapshot || snapshot.state === "DISABLED") return null;
      return (snapshot.access_path !== "m6-ssh" && snapshot.respire_backup) || { state: "UNAVAILABLE" };
    });
    const respireBackupTone = computed(() => {
      const reading = respireBackup.value;
      if (reading?.state !== "FRESH") return reading?.state;
      return reading.archive_status === "VERIFIED" && reading.recovery_status === "SAME_ARCHIVE" ? "FRESH" : "DEGRADED";
    });
    const listenerInventory = computed(() => serviceHealth.value?.listener_inventory);
    const listenerNodes = computed(() => {
      if (listenerInventory.value?.state !== "FRESH") return [];
      return Object.entries(CONFIG_BACKUP_HOSTS)
        .filter(([id]) => listenerInventory.value.nodes?.[id])
        .map(([id, name]) => ({ id, name, ...listenerInventory.value.nodes[id] }));
    });
    const m4ShadowDiagnostics = computed(() => {
      const snapshot = serviceHealth.value;
      if (!snapshot || snapshot.state === "DISABLED") return null;
      return (snapshot.access_path !== "m6-ssh" && snapshot.m4_shadow_diagnostics) || { state: "UNAVAILABLE" };
    });
    const currentM4ShadowDiagnostics = computed(() => ["OBSERVED", "DEGRADED"].includes(m4ShadowDiagnostics.value?.state)
      ? m4ShadowDiagnostics.value : null);
    const m4ShadowNodes = computed(() => Object.entries(currentM4ShadowDiagnostics.value?.nodes || {})
      .map(([id, state]) => ({ id, name: SHADOW_HOST_NAMES[id], state })));
    const derpRelayHealth = computed(() => {
      const snapshot = serviceHealth.value;
      if (!snapshot || snapshot.state === "DISABLED") return null;
      return (snapshot.access_path !== "m6-ssh" && snapshot.derp_relay_health) || { state: "UNAVAILABLE" };
    });
    const derpRelayRegions = computed(() => {
      if (derpRelayHealth.value?.state !== "FRESH") return [];
      const regions = derpRelayHealth.value.regions;
      return Object.entries(DERP_RELAY_REGION_NAMES).map(([id, name]) => ({ id, name, result: regions[id] }));
    });
    const derpRelayState = computed(() => {
      const reading = derpRelayHealth.value;
      if (reading?.state !== "FRESH") return reading?.state;
      const reachable = derpRelayRegions.value.every(row => row.result === "PASS");
      return reading.map_status === "OK" && reachable ? "FRESH" : "DEGRADED";
    });
    const shadowCoverage = computed(() => serviceHealth.value?.shadow_coverage);
    const currentShadowCoverage = computed(() => ["FRESH", "DEGRADED"].includes(shadowCoverage.value?.state)
      ? shadowCoverage.value : null);
    const shadowHosts = computed(() => {
      const samples = currentShadowCoverage.value?.hosts;
      return Object.entries(SHADOW_HOST_NAMES)
        .filter(([id]) => samples?.[id])
        .map(([id, name]) => ({ ...samples[id], id, name, reasonText: shadowReason(samples[id]) }));
    });
    const serviceIncidents = computed(() => serviceHealth.value?.service_incidents);
    const latestServiceIncident = computed(() => serviceIncidents.value?.recent_events?.[0]);
    const roleHealth = computed(() => serviceHealth.value?.role_health);
    const opsRole = computed(() => roleHealth.value?.roles?.["infra-ops-01"]);
    const networkRole = computed(() => roleHealth.value?.roles?.["infra-net-01"]);

    /* ── 派生统计 ── */
    const tiers = computed(() => [...new Set(hosts.value.map(h => h.tier).filter(Boolean))].sort());
    const zones = computed(() => [...new Set(hosts.value.map(h => h.zone).filter(Boolean))]);
    const countBy = s => hosts.value.filter(h => h.status === s).length;
    const projectedObservationAge = host => !Number.isFinite(host.observation_age_s) || host.observation_age_s < 0 ||
      !Number.isFinite(host.snapshot_received_at) || !Number.isFinite(freshnessClock.value)
      ? null
      : host.observation_age_s + Math.max(0, (freshnessClock.value - host.snapshot_received_at) / 1000);
    const liveSampledHosts = computed(() => stale.value ? [] : hosts.value.filter(host => projectedObservationAge(host) !== null && projectedObservationAge(host) <= fleetStaleAfter.value && !host.carried_forward));
    const liveCountBy = s => stale.value ? null : liveSampledHosts.value.filter(host => host.status === s).length;
    const countTier = t => dataState.value === "KNOWN" ? hosts.value.filter(h => h.tier === t).length : null;
    const liveHostCount = computed(() => stale.value ? null : liveSampledHosts.value.length);
    /* 两个口径: 可达(采到样本, 含指标越线) 与 健康(无越线). 同一分母, 不互相冒充。 */
    const liveReachableCount = computed(() => liveCountBy("up") === null
      ? null : liveSampledHosts.value.filter(host => REACHABLE_STATUSES.has(host.status)).length);
    const liveUpCount = computed(() => liveCountBy("up"));
    // Only up/warn/crit imply a current system-metric verdict. A reachable node
    // with an unavailable collection path does not establish healthy or breached metrics.
    const liveMetricBreachCount = computed(() => stale.value ? null : liveCountBy("warn") + liveCountBy("crit"));
    const liveMetricUnknownCount = computed(() => stale.value ? null : liveHostCount.value - liveUpCount.value - liveMetricBreachCount.value);
    const liveRelayOnlyCount = computed(() => liveCountBy("relay_unreachable"));
    const reachableRatio = computed(() => {
      const liveCount = liveHostCount.value;
      if (liveCount === null) return null;
      return liveCount ? Math.round((liveReachableCount.value / liveCount) * 100) : null;
    });
    const isFleetSnapshotFresh = (snapshotAt, snapshotAge, samples, now, ttl) => Number.isFinite(snapshotAt)
      && Number.isFinite(snapshotAge) && now >= snapshotAt && now - snapshotAt <= ttl * 1000
      && samples.some(host => projectedObservationAge(host) !== null && projectedObservationAge(host) <= ttl && !host.carried_forward);
    let freshnessTimer = null;
    const zoneSummary = computed(() => zones.value
      .map(z => `${zoneName(z)} ${hosts.value.filter(h => h.zone === z).length}`).join(" · "));
    /* 心跳横梁右侧的结构化站点图例（带维度色点——维度色只表分组, 不表状态） */
    const zoneLegend = computed(() => zones.value
      .map(z => ({ id: z, label: zoneName(z), count: hosts.value.filter(h => h.zone === z).length, color: zoneColor(z) })));

    function hostNodeTypes(host) {
      return Array.isArray(host.node_types)
        ? host.node_types.filter(type => typeof type === "string" && Object.hasOwn(nodeTypeLabels.value, type))
        : [];
    }
    const nodeTypeOptions = computed(() => {
      const memberships = hosts.value.map(hostNodeTypes);
      const present = new Set(memberships.flat());
      const options = [{ id: "all", label: "全部" }];
      for (const [id, label] of Object.entries(nodeTypeLabels.value)) {
        if (present.has(id) || filter.nodeType === id) options.push({ id, label });
      }
      if (memberships.some(types => types.length === 0) || filter.nodeType === "unclassified") {
        options.push({ id: "unclassified", label: "待分类" });
      }
      return options;
    });

    /* 阈值刻度：只取该指标"最先越线"的规则。
       op 口径 = 后端 hawkui/thresholds.py flatten() 产出的 op（值恰等于阈值即越线，
       与采集器 tools/collect.py 的 breaches() 同口径）。
       THRESHOLD_OP 是前端**唯一**的 op 出处：不写死在内联比较里，改后端 op 时
       同步改这一处即可；漏改会被 tests/test_hawkui_ui_contract.py 的静态守卫打红
       （否则本过滤器恒空 ⇒ 阈值刻度线/越线说明/余量读数静默消失，无其它测试能发现）。*/
    const THRESHOLD_OP = ">=";
    const thresholdFor = metric => {
      const rules = (thresholds.value || []).filter(r => r.metric === metric && r.op === THRESHOLD_OP);
      if (!rules.length) return null;
      return rules.reduce((a, b) => (b.value < a.value ? b : a));
    };
    /* 越线判定归属服务端：custom_alerts（含 for_minutes 语义）+ 主机 breaches */
    const alertSeverityByHost = computed(() => {
      const map = new Map();
      if (dataState.value !== "KNOWN" || stale.value) return map;
      for (const a of customAlerts.value) {
        map.set(a.host + "|" + a.metric, a.severity === "crit" ? "crit" : "warn");
      }
      return map;
    });
    const meterState = (metric, host) => {
      if (!host) return "none";
      const sev = alertSeverityByHost.value.get(host.id + "|" + metric);
      if (sev) return sev;
      const breachKey = BREACH_KEY[metric];
      const breach = breachKey ? host.breaches?.[breachKey] : null;
      if (breach === "crit" || breach === "warn") return breach;
      return typeof host[metric] === "number" ? "ok" : "none";
    };
    const thresholdNote = (metric, host) => {
      const t = thresholdFor(metric);
      if (!t) return "";
      const sev = meterState(metric, host);
      return (sev === "warn" || sev === "crit") ? `阈值 ${t.value} · 越线` : `阈值 ${t.value}`;
    };
    /* 余量读数: "离告警线还有多远" 比裸数值更接近运维要问的问题。
       只给百分比类指标(负载/核这类不同量纲的不套)。 */
    const PCT_METRICS = new Set(["cpu_used_pct", "mem_used_pct", "disk_used_pct", "swap_used_pct"]);
    /* 机器墙三柱微图: 每指标一柱(高度=百分比, 色=状态, 顶=数字), 从文字表变可视化 */
    const HOST_BAR_METRICS = [
      ["cpu_used_pct", "CPU"],
      ["mem_used_pct", "内存"],
      ["disk_used_pct", "磁盘"],
    ];
    const hostBars = h => HOST_BAR_METRICS.map(([key, label]) => {
      const v = h?.[key];
      const t = thresholdFor(key);
      return {
        key, label,
        num: fmt1(v),
        pct: typeof v === "number" ? String(Math.max(2, Math.min(100, v))) + "%" : "0%",
        state: meterState(key, h),
        tick: t ? String(Math.max(0, Math.min(100, t.value))) + "%" : null,
        tickAt: t ? t.value : null,
      };
    });
    const marginText = (metric, host) => {
      if (!PCT_METRICS.has(metric)) return "";
      const t = thresholdFor(metric);
      if (!t || typeof host?.[metric] !== "number") return "";
      const left = t.value - host[metric];
      if (left < 0) return "越 " + Math.abs(Math.round(left));
      return "余 " + Math.round(left);
    };
    const marginClass = (metric, host) => {
      if (!PCT_METRICS.has(metric)) return "";
      const t = thresholdFor(metric);
      if (!t || typeof host?.[metric] !== "number") return "";
      const left = t.value - host[metric];
      if (left < 0) return "over";
      if (left <= 10) return "tight";
      return "";
    };

    /* 需要关注：状态异常 或 服务端已判定的阈值越线。
     * 清单声明"预期离线"的机器不进这里 —— 那是预期状态, 不是故障。 */
    const alertsByHost = computed(() => {
      const map = new Map();
      if (dataState.value !== "KNOWN" || stale.value) return map;
      for (const a of customAlerts.value) {
        if (!map.has(a.host)) map.set(a.host, []);
        map.get(a.host).push(a);
      }
      return map;
    });
    /* Current summaries share the same per-host freshness boundary as reachability. */
    const currentAlertSamples = liveSampledHosts;
    const attention = computed(() => currentAlertSamples.value
      .filter(h => dataState.value === "KNOWN" && !isExpectedOffline(h) && !isNotCollected(h) && !isTransient(h)
        && (PROBLEM_STATUSES.has(h.status) || alertsByHost.value.has(h.id)))
      .slice()
      .sort((a, b) => (STATUS_SEVERITY[a.status] ?? 9) - (STATUS_SEVERITY[b.status] ?? 9)
        || (alertsByHost.value.has(a.id) ? 0 : 1) - (alertsByHost.value.has(b.id) ? 0 : 1)
        || a.id.localeCompare(b.id)));
    const thresholdHitCount = computed(() => dataState.value === "KNOWN" && !stale.value
      ? [...alertsByHost.value.keys()].filter(id => currentAlertSamples.value.some(host => host.id === id)).length
      : null);
    /* 故障分层计数: 持续故障 / 瞬时抖动 / 预期离线 三者互斥, 不重复计入 */
    const faultCount = computed(() => currentAlertSamples.value.filter(isFault).length);
    const transientCount = computed(() => currentAlertSamples.value.filter(isTransient).length);
    const expectedOfflineCount = computed(() => hosts.value.filter(isExpectedOffline).length);
    const notCollectedCount = computed(() => hosts.value.filter(isNotCollected).length);
    /* 真实不可达: 持续故障里的采集失败类(不含预期离线) */
    const realDownCount = computed(() => currentAlertSamples.value
      .filter(h => isFault(h) && UNREACHABLE_STATUSES.has(h.status)).length);
    /* 持续故障的构成(按失败类型拆开, 让摘要卡不必反推) */
    const faultStatusCounts = computed(() => ({
      down: currentAlertSamples.value.filter(h => isFault(h) && h.status === "down").length,
      timeout: currentAlertSamples.value.filter(h => isFault(h) && h.status === "timeout").length,
      noaccess: currentAlertSamples.value.filter(h => isFault(h) && h.status === "noaccess").length,
      metric: currentAlertSamples.value.filter(h => isFault(h) && (h.status === "crit" || h.status === "warn")).length,
    }));
    /* 关注区默认只铺最严重的一批，避免异常机器多时把首屏吃光 */
    const ATTENTION_PREVIEW = 6;
    const attentionExpanded = ref(false);
    const attentionShown = computed(() =>
      attentionExpanded.value ? attention.value : attention.value.slice(0, ATTENTION_PREVIEW));
    const attentionHidden = computed(() => Math.max(0, attention.value.length - ATTENTION_PREVIEW));
    const hasMetrics = h => ["cpu_used_pct", "mem_used_pct", "disk_used_pct"]
      .some(k => typeof h?.[k] === "number");

    const attentionReason = h => {
      const hits = alertsByHost.value.get(h.id) || [];
      if (hits.length) {
        const a = hits[0];
        return `${metricName(a.metric)} ${a.op} ${a.threshold} · 已越线${hits.length > 1 ? `（另 ${hits.length - 1} 项）` : ""}`;
      }
      if (h.status === "down") return `无法连接 · 最后一次尝试 ${fmtAge(h.attempt_age_s)}`;
      if (h.status === "timeout") return `采集超时 · 最后一次尝试 ${fmtAge(h.attempt_age_s)}`;
      if (h.status === "noaccess") return `无法采集（通道或权限不可用）· 尝试 ${fmtAge(h.attempt_age_s)}`;
      if (h.status === "crit" || h.status === "warn") {
        const breaches = Object.entries(h.breaches || {}).filter(([, v]) => v);
        if (breaches.length) return breaches.map(([k, v]) => `${k} ${v}`).join(" · ");
        return "样本阈值越线";
      }
      if (h.status === "skipped") return "本轮未采集";
      return `状态异常 · ${statusName(h.status)}`;
    };

    /* ── 筛选 / 分组 ── */
    /* 「异常」= 持续故障 + 阈值命中主机; 瞬时抖动单列一档, 不混进异常 */
    const isProblem = h => isFault(h) || alertsByHost.value.has(h.id);
    const filteredHosts = computed(() => hosts.value.filter(h => {
      const st = filter.status;
      const statusOk = !st
        || (st === "up" && h.status === "up")
        || (st === "problem" && isProblem(h))
        || (st === "transient" && isTransient(h))
        || (st === "idle" && (h.status === "skipped" || h.status === "unknown" || isNotCollected(h)));
      return statusOk
        && (!filter.tier || h.tier === filter.tier)
        && (!filter.zone || h.zone === filter.zone)
        && (filter.nodeType === "all" || (filter.nodeType === "unclassified"
          ? hostNodeTypes(h).length === 0
          : hostNodeTypes(h).includes(filter.nodeType)))
        && (!filter.q || [h.id, h.access_name, h.display_name, h.role].some(name =>
          String(name || "").toLowerCase().includes(filter.q.toLowerCase())));
    }).sort((a, b) => (STATUS_SEVERITY[a.status] ?? 9) - (STATUS_SEVERITY[b.status] ?? 9)
      || String(a.zone).localeCompare(String(b.zone))
      || a.id.localeCompare(b.id)));

    const statusOptions = computed(() => [
      { id: "", label: "全部", count: hosts.value.length },
      { id: "up", label: "正常", count: countBy("up") },
      { id: "problem", label: "异常", count: hosts.value.filter(isProblem).length },
      { id: "transient", label: "抖动", count: hosts.value.filter(h => !h.carried_forward && isTransient(h)).length },
      { id: "idle", label: "未采集", count: hosts.value.filter(h => h.status === "skipped" || h.status === "unknown" || isNotCollected(h)).length },
    ]);
    const groupOptions = [{ id: "none", label: "无" }, { id: "zone", label: "站点" }, { id: "tier", label: "层级" }];
    /* 墙内排序: 故障在前。同一组里也按严重度排 —— "谁坏了"永远在最上面。 */
    const bySeverity = (a, b) =>
      (STATUS_SEVERITY[a.status] ?? 5) - (STATUS_SEVERITY[b.status] ?? 5)
      || String(hostLabel(a)).localeCompare(String(hostLabel(b)));
    const groupedHosts = computed(() => {
      const list = filteredHosts.value.slice().sort(bySeverity);
      if (group.value === "none") {
        return [{ key: "all", label: "全部机器", hosts: list, problems: list.filter(isFault).length }];
      }
      const field = group.value === "zone" ? "zone" : "tier";
      const buckets = new Map();
      for (const h of list) {
        const key = h[field] || "?";
        if (!buckets.has(key)) buckets.set(key, []);
        buckets.get(key).push(h);
      }
      const order = group.value === "zone" ? zones.value : tiers.value;
      return [...buckets.entries()].map(([key, items]) => ({
        key,
        label: group.value === "zone" ? zoneName(key) : key,
        hosts: items.sort(bySeverity),
        problems: items.filter(isFault).length,
      })).sort((a, b) => {
        const ai = order.indexOf(a.key), bi = order.indexOf(b.key);
        return (ai < 0 ? 99 : ai) - (bi < 0 ? 99 : bi);
      });
    });

    /* ── 机队心跳带(顶栏签名元素) ──────────────────────────
       每台机一格, 按严重度排 —— 10px 高就回答了"整体是否健康",
       同时是一根导航条: 点哪格跳哪台。 */
    const pulseHosts = computed(() => hosts.value.slice().sort(bySeverity).map(h => {
      /* 快照未知/过期时横梁不许再按 last-known 状态色冒充当前健康: 换成中性未知纹样,
         但保留每格跳转导航。 */
      const unknown = dataState.value !== "KNOWN" || stale.value;
      let tone = "idle";
      if (unknown) tone = "unknown";
      else if (h.status === "up" && !isExpectedOffline(h)) tone = "ok";
      else if (h.status === "down" || h.status === "crit") tone = "crit";
      else if (h.status === "warn" || h.status === "timeout" || h.status === "noaccess") tone = "warn";
      else if (isExpectedOffline(h) || isNotCollected(h)) tone = "idle";
      const label = unknown ? `${hostLabel(h)} · 状态未知（最近一次快照）`
        : `${hostLabel(h)} · ${statusText(h)}`;
      const where = [h.zone ? zoneName(h.zone) : null, h.tier || null].filter(Boolean).join(" · ");
      return { id: h.id, tone, host: h, title: where ? `${label} · ${where}` : label };
    }));
    const hasFilter = computed(() => Boolean(filter.tier || filter.zone || filter.status
      || (filter.nodeType && filter.nodeType !== "all") || filter.q));
    const resetFilter = () => {
      filter.tier = ""; filter.zone = ""; filter.status = "";
      filter.nodeType = "all"; filter.q = "";
    };

    /* 快照不可信(读取失败或已过期)时, 所有「当前」结论都不可用 —— 单一定义, 两个名字同源。 */
    const overviewSnapshotUnknown = computed(() => dataState.value !== "KNOWN" || stale.value);
    const serviceObservation = computed(() => serviceObservationSummary(serviceHealth.value));
    const roleObservation = computed(() => roleObservationSummary(roleHealth.value));
    const backupObservation = computed(() => configBackupObservationSummary(configBackup.value));
    const unitObservation = computed(() => unitServiceObservationSummary(unitServiceHealth.value));
    const incidentObservation = computed(() => incidentObservationSummary(serviceIncidents.value));
    const unitEndpointObservation = computed(() => unitEndpointObservationSummary(unitEndpointHealth.value, unitEndpointAlerts.value));
    /* ── 观测链路状态带（8 段 chip，明细在抽屉） ── */
    const obsTone = state => {
      if (state === "FRESH" || state === "PASS" || state === "OK") return "ok";
      if (state === "STALE" || state === "DEGRADED" || state === "REVIEW" || state === "CLOCK_SKEW") return "warn";
      if (state === "FAILED" || state === "FAIL") return "crit";
      return "idle";
    };
    const obsChips = computed(() => {
      const sh = serviceHealth.value || {};
      const chips = [];
      const add = (id, name, state, tone, age) => chips.push({ id, name, state, tone, age });
      const ageText = v => (v == null ? "无样本" : fmtAge(v));
      add("svc", "服务健康", serviceObservation.value.label, serviceObservation.value.tone, ageText(sh.age_seconds));
      const rh = roleHealth.value;
      add("role", "235H 中枢", roleObservation.value.label, roleObservation.value.tone, ageText(rh?.age_seconds));
      const cb = configBackup.value;
      // 新鲜度看【样本】年龄(observed_at)；"最近一次备份尝试"是另一件事，放在抽屉里。
      const backupAge = cb?.observed_at != null ? Math.max(0, Date.now() / 1000 - cb.observed_at) : null;
      add("backup", "配置备份", backupObservation.value.label, backupObservation.value.tone, ageText(backupAge));
      const li = listenerInventory.value;
      const s4 = li?.state || "UNAVAILABLE";
      add("listener", "监听对账", li?.state === "FRESH" ? (LISTENER_INVENTORY_STATES[li.verdict] || "无法判定") : (HEALTH_STATE_TEXT[s4] || s4),
        li?.state === "FRESH" ? (li.verdict === "PASS" ? "ok" : "warn") : obsTone(s4), ageText(li?.age_seconds));
      const sc = shadowCoverage.value;
      const s5 = sc?.state || "UNAVAILABLE";
      add("shadow", "站点采样", s5 === "FRESH" && sc?.scope === "partial" ? "部分范围采样新鲜" : (HEALTH_STATE_TEXT[s5] || s5),
        s5 === "FRESH" && sc?.scope === "partial" ? "warn" : obsTone(s5), ageText(sc?.age_seconds));
      const us = unitServiceHealth.value;
      add("unit", "单位应用", unitObservation.value.label, unitObservation.value.tone, ageText(us?.age_seconds));
      const si = serviceIncidents.value;
      add("incident", "服务事件", incidentObservation.value.label, incidentObservation.value.tone, ageText(si?.age_seconds));
      const s7 = si?.ledger_status || "UNAVAILABLE";
      const currentSource = s7 === "FRESH" && si?.source?.status === "FRESH" && si?.counts?.open_source === 0 &&
        Number.isInteger(si?.counts?.open_service) && si.counts.open_service >= 0;
      add("ledger", "事件账本", s7 === "FRESH" && !currentSource ? "账本新鲜 · 来源未核实" : (HEALTH_STATE_TEXT[s7] || s7),
        s7 === "FRESH" && !currentSource ? "warn" : obsTone(s7), ageText(si?.age_seconds));
      return chips;
    });

    /* ── 告警处置 ── */
    const hostById = computed(() => new Map(hosts.value.map(h => [h.id, h])));
    /* 清单声明预期离线 / 未声明 SSH 入口的机器: 其 reach 告警不作为故障,
       但仍要可见(引擎确实在报) —— 归入"不作为故障"组, 不占严重/警告位。 */
    const alertLayerNote = a => {
      const h = hostById.value.get(a.host);
      if (!h) return "";
      if (isExpectedOffline(h)) return "清单声明预期离线 · 不作为故障";
      if (isNotCollected(h)) return "清单未声明 SSH 入口 · 不作为故障";
      return "";
    };
    const firingAlerts = computed(() => Object.entries(fleetAlerts.value)
      .filter(([k, v]) => dataState.value === "KNOWN" && !stale.value && v.status === "firing" && (v.severity === "warn" || v.severity === "crit"))
      .map(([key, v]) => ({
        key, count: v.count || 1, msg: (v.msg || "").slice(0, 90),
        host: (v.host || key.split("/")[0]), check: (v.check || key.split("/")[1] || ""),
        severity: v.severity === "crit" ? "crit" : "warn",
        note: "",
      }))
      .map(a => ({ ...a, note: alertLayerNote(a) }))
      .sort((a, b) => (a.severity === b.severity ? b.count - a.count : a.severity === "crit" ? -1 : 1))
    );
    /* 信息级 firing(reach 的 optional/mobile 策略、drift 提示): 引擎在报, 但不叫醒人。
     * 徽章要把它算进去 —— 只写"6 条 firing"而 hub 实际 10 条, 数字对不上。 */
    const infoFiringAlerts = computed(() => Object.entries(fleetAlerts.value)
      .filter(([k, v]) => dataState.value === "KNOWN" && !stale.value && v.status === "firing" && v.severity === "info").length);
    const alertGroups = computed(() => [
      { id: "crit", label: "严重", items: firingAlerts.value.filter(a => a.severity === "crit" && !a.note) },
      { id: "warn", label: "警告", items: firingAlerts.value.filter(a => a.severity === "warn" && !a.note) },
      { id: "muted", label: "不作为故障", items: firingAlerts.value.filter(a => a.note) },
    ].filter(g => g.items.length));
    /* 同 check 聚合: 19 条里 swap×6/known-hosts×4 同类平铺是乱源。
       ≥2 台同 check 折成聚合行(点击展开逐台处置), 单条保持现状。 */
    const expandedAgg = ref(new Set());
    const isAggOpen = check => expandedAgg.value.has(check);
    function toggleAgg(check) {
      const s = new Set(expandedAgg.value);
      s.has(check) ? s.delete(check) : s.add(check);
      expandedAgg.value = s;
    }
    const alertRows = g => {
      const byCheck = new Map(); const rows = [];
      for (const a of g.items) {
        const slot = byCheck.get(a.check);
        if (!slot) { byCheck.set(a.check, a); rows.push(a); continue; }
        if (!slot.agg) {
          const agg = { agg: true, check: a.check, hosts: [slot, a],
                        total: slot.count + a.count,
                        worst: a.count >= slot.count ? a : slot, key: "agg:" + a.check };
          rows[rows.indexOf(slot)] = agg; byCheck.set(a.check, agg);
        } else {
          slot.hosts.push(a); slot.total += a.count;
          if (a.count >= slot.worst.count) slot.worst = a;
        }
      }
      return rows;
    };
    const alertOpMsg = ref("");
    async function actAlert(a, action) {
      alertOpMsg.value = `${action} ${a.key} …`;
      try {
        const r = await fetch("/api/notify", {
          method: "POST", headers: { "Content-Type": "application/json", "X-Hawk-Token": exec.token },
          body: JSON.stringify({ action, host: a.host, check: a.check, for_minutes: 60 }),
        });
        const d = await r.json();
        alertOpMsg.value = d.ok ? `✅ ${action} ${a.key} 完成` : `❌ ${d.error || d.output || "失败"}`;
      } catch (e) { alertOpMsg.value = `❌ ${String(e)}`; }
    }

    /* ── WebSocket(自动重连) ── */
    function connectWS() {
      const proto = location.protocol === "https:" ? "wss" : "ws";
      ws = new WebSocket(`${proto}://${location.host}/ws`);
      ws.onopen = () => { coverageSnapshot.value = null; wsOk.value = true; };
      ws.onclose = () => { coverageSnapshot.value = null; wsOk.value = false; clearTimeout(wsTimer); wsTimer = setTimeout(connectWS, 2000); };
      ws.onerror = () => ws.close();
      ws.onmessage = ev => {
        const msg = JSON.parse(ev.data);
        if (msg.type === "snapshot") {
          nodeTypeLabels.value = msg.node_type_labels || {};
          freshnessClock.value = Date.now();
          coverageSnapshot.value = { passive_coverage: msg.passive_coverage, ts: msg.ts,
            stale_after_s: msg.stale_after_s, data_state: msg.data_state, host_count: Object.keys(msg.hosts || {}).length };
          const receiptElapsed = Number.isFinite(msg.age_s) ? msg.age_s : 0;
          hosts.value = Object.entries(msg.hosts || {}).map(([id, h]) => ({ id, ...h, snapshot_age_s: h.snapshot_age_s ?? receiptElapsed, snapshot_received_at: freshnessClock.value }));
          age.value = msg.age_s;
          fleetSnapshotAge.value = Number.isFinite(msg.age_s) ? msg.age_s : null;
          fleetStaleAfter.value = Number.isFinite(msg.stale_after_s) ? msg.stale_after_s : 900;
          const validHosts = Object.values(hosts.value).filter(host => Number.isFinite(host.observation_age_s));
          fleetSnapshotAt.value = Number.isFinite(msg.ts) ? msg.ts * 1000 : null;
          const snapshotDataState = msg.data_state === "UNKNOWN" ? "UNKNOWN" : "KNOWN";
          dataState.value = snapshotDataState;
          const sampleTtl = fleetStaleAfter.value;
          stale.value = snapshotDataState !== "KNOWN" || msg.stale || fleetSnapshotAt.value === null || validHosts.length === 0 || !isFleetSnapshotFresh(fleetSnapshotAt.value, fleetSnapshotAge.value, validHosts, freshnessClock.value, sampleTtl);
          for (const [id, host] of Object.entries(msg.hosts || {})) {
            if (host) {
              const carriedForward = host.carried_forward === true || (msg.collection_scope === "partial" && Array.isArray(msg.selected_host_ids) && !msg.selected_host_ids.includes(id));
              host.carried_forward = carriedForward;
              const projectedHost = hosts.value.find(sample => sample.id === id);
              if (projectedHost) projectedHost.carried_forward = carriedForward;
            }
          }
          collectorName.value = msg.collector || "";
          if (snapshotDataState === "KNOWN") customAlerts.value = msg.custom_alerts || [];
          if (snapshotDataState === "KNOWN") fleetAlerts.value = msg.fleet_alerts || {};
          else if (msg.fleet_alerts && typeof msg.fleet_alerts === "object") {
            fleetAlerts.value = Object.fromEntries(Object.entries(msg.fleet_alerts).map(([key, alert]) => [key, {...alert, status: "unknown", severity: "info", current_state: "UNKNOWN"}]));
          }
          if (snapshotDataState === "KNOWN" && Array.isArray(msg.thresholds)) thresholds.value = msg.thresholds;
          if (detail.value && msg.hosts[detail.value.id]) {
            detail.value = { id: detail.value.id, ...msg.hosts[detail.value.id] };
          }
          if (tab.value === "topology") renderTopoSoon();
        } else if (msg.type === "alerts" && dataState.value === "KNOWN") {
          customAlerts.value = msg.custom_alerts || [];
        } else if (msg.type === "topology") {
          renderTopo(msg);
        }
      };
    }

    /* ── 单机详情 + 历史图表 ── */
    /* 模态焦点管理: 打开时记住触发元素并把焦点移进对话框, 关闭时归还;
       Tab 在对话框内循环, 键盘用户不会不小心钻到背景页面。 */
    let detailReturnFocus = null;
    async function openHost(h) {
      detail.value = h;
      historyNote.value = "";
      detailReturnFocus = document.activeElement;
      await nextTick();
      const dialog = document.getElementById("hostDetail");
      (dialog?.querySelector('.modal-nav button[aria-label="关闭"]') || dialog)?.focus();
      drawDetailCharts(h.id);
    }
    function closeHost() {
      detail.value = null;
      Object.values(charts).forEach(c => c && c.dispose());
      Object.keys(charts).forEach(k => delete charts[k]);
      const target = detailReturnFocus;
      detailReturnFocus = null;
      if (target && typeof target.focus === "function" && document.contains(target)) target.focus();
    }
    const MODAL_FOCUSABLE = 'a[href], button:not([disabled]), input, select, textarea, [tabindex]:not([tabindex="-1"])';
    const onModalKeydown = event => {
      if (event.key !== "Tab") return;
      const dialog = document.getElementById("hostDetail");
      if (!dialog) return;
      const items = [...dialog.querySelectorAll(MODAL_FOCUSABLE)]
        .filter(el => el.offsetParent !== null || el === document.activeElement);
      if (!items.length) return;
      const first = items[0], last = items[items.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    };
    function detailHostNav(delta) {
      if (!detail.value) return;
      const list = hosts.value;
      const idx = list.findIndex(h => h.id === detail.value.id);
      if (idx < 0) return;
      const next = list[(idx + delta + list.length) % list.length];
      detail.value = next;
      drawDetailCharts(next.id);
    }
    const detailBreaches = computed(() => {
      const b = detail.value?.breaches || {};
      return Object.entries(b).filter(([, v]) => v).map(([k, v]) => ({ k, v }));
    });
    const detailKpis = computed(() => {
      const d = detail.value;
      if (!d) return [];
      const kpi = (key, label, value, tone, note, pct) => ({ key, label, value, tone: tone || "", note: note || "", pct: (pct == null || Number.isNaN(+pct)) ? null : Math.max(2, Math.min(100, +pct)) });
      const netRx = d.net_rx_kbps == null ? "—" : fmtK(d.net_rx_kbps);
      const netTx = d.net_tx_kbps == null ? "—" : fmtK(d.net_tx_kbps);
      const probeTone = typeof d.probe_ms === "number" && d.probe_ms > 5000 ? "warn" : "";
      const probeNote = typeof d.probe_ms === "number" && d.probe_ms > 5000 ? "慢（>5s）" : "";
      return [
        kpi("cpu", "CPU", fmt1(d.cpu_used_pct) + "%", meterState("cpu_used_pct", d), thresholdNote("cpu_used_pct", d), d.cpu_used_pct),
        kpi("mem", "内存", fmt1(d.mem_used_pct) + "%", meterState("mem_used_pct", d), thresholdNote("mem_used_pct", d), d.mem_used_pct),
        kpi("disk", "磁盘", fmt1(d.disk_used_pct) + "%", meterState("disk_used_pct", d), thresholdNote("disk_used_pct", d), d.disk_used_pct),
        kpi("swap", "Swap", fmt1(d.swap_used_pct) + "%", meterState("swap_used_pct", d), thresholdNote("swap_used_pct", d), d.swap_used_pct),
        kpi("load", "负载 / 核", fmt1(d.load_per_core), meterState("load_per_core", d), thresholdNote("load_per_core", d)),
        kpi("cores", "核心", d.cores ?? "—"),
        kpi("uptime", "运行时长", fmtDur(d.uptime_s)),
        kpi("probe", "探测延迟", typeof d.probe_ms === "number" ? d.probe_ms + "ms" : "—", probeTone, probeNote),
        kpi("net", "网络 kbps", "↓" + netRx, "", "↑" + netTx + (netTx === "—" ? " · 上传历史未采集" : "")),
      ];
    });

    async function drawDetailCharts(host) {
      let hist;
      try {
        const r = await fetch(`/api/history?host=${encodeURIComponent(host)}&hours=${detailRange.value}`);
        hist = await r.json();
      } catch { return; }
      if (detail.value?.id !== host) return;
      const x = (hist.ts || []).map(fmtTs);
      const txCount = (hist.net_tx_kbps || []).filter(v => v != null).length;
      historyNote.value = txCount === 0
        ? "上传历史未采集（history.jsonl 无 net_tx 样本）"
        : `上传样本 ${txCount} 条`;
      const axisText = { fontSize: 11, color: "#46586e" };
      const mk = (el, series, colors, area, extra) => {
        if (!el) return null;
        const c = echarts.init(el);
        const yAxis = extra?.secondAxis
          ? [
            { type: "value", axisLabel: axisText, splitLine: { lineStyle: { color: "#e3e9f1" } } },
            { type: "value", position: "right", axisLabel: axisText, splitLine: { show: false } },
          ]
          : { type: "value", axisLabel: axisText, splitLine: { lineStyle: { color: "#e3e9f1" } } };
        c.setOption({
          grid: { left: 44, right: extra?.right || 14, top: 16, bottom: 26 },
          ...(extra?.zoom ? { dataZoom: [{ type: "inside", zoomOnMouseWheel: false, zoomOnDrag: true, moveOnMouseWheel: false }] } : {}),
          tooltip: { trigger: "axis", textStyle: { fontSize: 12 } },
          xAxis: { type: "category", data: x, axisLabel: axisText, axisLine: { lineStyle: { color: "#c2cfdc" } } },
          yAxis,
          series: series.map((s, i) => ({
            type: "line", data: s.data, name: s.name, showSymbol: false, smooth: true,
            lineStyle: { width: 1.8, color: colors[i] }, itemStyle: { color: colors[i] },
            areaStyle: area ? { opacity: .12 } : undefined,
            ...(s.yAxisIndex ? { yAxisIndex: s.yAxisIndex } : {}),
            ...(s.markLine ? { markLine: s.markLine } : {}),
          })),
        });
        return c;
      };
      const markFor = metric => {
        const t = thresholdFor(metric);
        if (!t) return undefined;
        return {
          silent: true, symbol: "none",
          lineStyle: { color: "#ad6c0e", type: "dashed", width: 1.2 },
          label: { formatter: `阈值 ${t.value}`, fontSize: 11, color: "#ad6c0e", position: "insideEndTop" },
          data: [{ yAxis: t.value }],
        };
      };
      charts.cpu = mk(chartEls.cpu, [{ name: "CPU%", data: hist.cpu_used_pct, markLine: markFor("cpu_used_pct") }], ["#4F46E5"], true, { zoom: true });
      charts.mem = mk(chartEls.mem, [{ name: "内存%", data: hist.mem_used_pct, markLine: markFor("mem_used_pct") }], ["#6f55c4"], true, { zoom: true });
      charts.load = mk(chartEls.load, [{ name: "负载/核", data: hist.load_per_core, markLine: markFor("load_per_core") }], ["#12867a"], true, { zoom: true });
      charts.net = mk(chartEls.net, [
        { name: "↓ 下载", data: hist.net_rx_kbps },
        { name: "↑ 上传", data: hist.net_tx_kbps, yAxisIndex: 1 },
      ], ["#4F46E5", "#c44a64"], false, { secondAxis: true, right: 46, zoom: true });
      charts.disk = mk(chartEls.disk, [{ name: "磁盘%", data: hist.disk_used_pct, markLine: markFor("disk_used_pct") }], ["#ad6c0e"], true, { zoom: true });
      charts.swap = mk(chartEls.swap, [{ name: "Swap%", data: hist.swap_used_pct, markLine: markFor("swap_used_pct") }], ["#c44a64"], true, { zoom: true });
    }

    /* ── 拓扑：确定性径向布局 ── */
    const topoZones = ref([]);
    const topoLinkCount = ref(0);
    const topoPeerCount = ref(0);
    const topoZoneFilter = ref("");
    const lastTopo = ref(null);
    /* 拓扑视图: sites=站点泳道(默认, 可读) / graph=连通图(链路语义) */
    const topoView = ref("sites");
    const topoStatusFilter = ref("");
    const topoQuery = ref("");
    const topoZoneStats = computed(() => {
      const rows = [];
      for (const z of topoZones.value) {
        const items = (lastTopo.value?.nodes || []).filter(n =>
          (n.zone in ZONE_RING ? n.zone : "unmanaged") === z.zone);
        const online = items.filter(n => REACHABLE_STATUSES.has(n.status)).length;
        const bad = items.filter(n => PROBLEM_STATUSES.has(n.status)).length;
        rows.push({ zone: z.zone, total: items.length, online, bad, count: z.count });
      }
      return rows;
    });
    const setTopoZone = zone => {
      topoZoneFilter.value = topoZoneFilter.value === zone ? "" : zone;
      if (lastTopo.value) renderTopo(lastTopo.value);
    };

    /* ── 拓扑: 站点泳道数据源 ──────────────────────────────────────────
     * 原实现把 38 台机摆成以观测端为心的同心圆, 标签互相压 ⇒ 读不出结构。
     * 改成"每台机一格"的泳道网格: 站点成行、机器成列, 结构一眼可见。
     * 链路语义(经由哪个 DERP 中继)保留为每台机的可达路径标记。 */
    const topoRelayMap = computed(() => {
      const map = new Map();
      const t = lastTopo.value;
      if (!t) return map;
      /* 观测端 = 跑面板的这台机。服务端给 observer 就用它; 没给时退回 hub
       * (旧服务端把两者当同一个 —— 链路全部从 hub 发起)。 */
      const observer = t.observer || t.hub;
      for (const l of t.links || []) {
        const relay = l.relay || "direct";
        if (l.source === observer) map.set(l.target, relay);
        else if (l.target === observer) map.set(l.source, relay);
      }
      return map;
    });
    const topoRelayLabel = relay => RELAY_LABELS[relay] || (relay ? relay.toUpperCase() : "—");
    const topoRelayOf = id => topoRelayLabel(topoRelayMap.value.get(id));
    const topoRelayStats = computed(() => {
      const counts = new Map();
      for (const relay of topoRelayMap.value.values()) {
        counts.set(relay, (counts.get(relay) || 0) + 1);
      }
      return [...counts.entries()]
        .map(([relay, count]) => ({ relay, count, label: topoRelayLabel(relay) }))
        .sort((a, b) => b.count - a.count);
    });
    const topoVisible = computed(() => {
      const q = topoQuery.value.trim().toLowerCase();
      return (lastTopo.value?.nodes || []).filter(n => {
        const zone = n.zone in ZONE_RING ? n.zone : "unmanaged";
        if (topoZoneFilter.value && zone !== topoZoneFilter.value) return false;
        const pill = statusPill(n);
        if (topoStatusFilter.value === "up" && !REACHABLE_STATUSES.has(n.status)) return false;
        if (topoStatusFilter.value === "bad" && pill !== "crit" && pill !== "warn") return false;
        if (topoStatusFilter.value === "idle" && pill !== "idle") return false;
        if (q) {
          const hay = `${n.name || ""} ${n.id || ""} ${n.access_name || ""} ${n.role || ""} ${zoneName(n.zone)}`.toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      });
    });
    const topoTotals = computed(() => {
      const nodes = lastTopo.value?.nodes || [];
      return {
        total: nodes.length,
        up: nodes.filter(n => REACHABLE_STATUSES.has(n.status)).length,
        bad: nodes.filter(n => ["crit", "warn"].includes(statusPill(n))).length,
        idle: nodes.filter(n => statusPill(n) === "idle").length,
      };
    });
    /* ── 观察域(算力/存储/网络三域) ─────────────────────────────
     * 服务端 hawkui/domains.py 把采集状态 + 清单 + 阈值 + 现场发现层投影成
     * 统一对象形状(指标 × 判定 × 证据 × 新鲜度)。前端只渲染, 不二次推断 ——
     * 阈值判定在服务端已经按 thresholds.toml 做完, 这里不再造第二套标准。 */
    const domains = ref(null);
    const domainKey = ref("compute");
    const domainsObservedAt = ref(null);
    async function loadDomains() {
      try {
        const r = await fetch("/api/domains");
        if (r.ok === false) throw new Error(`domains ${r.status}`);
        const body = await r.json();
        if (!body || typeof body !== "object" || !body.domains) throw new Error("domains malformed");
        domains.value = body;
        domainsObservedAt.value = Date.now();
      } catch { domains.value = null; domainsObservedAt.value = null; }
    }
    /* 观察域三域的「正常」只是各自样本的投影: 主快照读取失败/过期, 或投影自己已老,
       都不能把它当当前结论展示。 */
    const domainsStale = computed(() => {
      const d = domains.value;
      if (!d) return true;
      if (d.source?.data_state !== "KNOWN" || d.source?.stale) return true;
      const staleAfter = Number.isFinite(d.stale_after_s) && d.stale_after_s > 0 ? d.stale_after_s : 600;
      const since = (freshnessClock.value - (domainsObservedAt.value ?? 0)) / 1000;
      const generated = Number.isFinite(d.generated_at) ? freshnessClock.value / 1000 - d.generated_at : Infinity;
      return since > staleAfter || generated > staleAfter;
    });
    const domainList = computed(() => Object.values(domains.value?.domains || {}));
    const currentDomain = computed(() => domains.value?.domains?.[domainKey.value] || null);
    const DOM_STATUS_TEXT = { ok: "正常", warn: "关注", crit: "异常", stale: "数据过期", unknown: "未知", none: "未采集" };
    const domStatusText = s => DOM_STATUS_TEXT[s] || s || "—";
    const DOM_METRIC_NAMES = {
      cpu_used_pct: "CPU", mem_used_pct: "内存", swap_used_pct: "Swap", disk_used_pct: "磁盘",
      load_per_core: "负载/核", temp_c: "温度", fan_rpm: "风扇", probe_ms: "探测",
      neighbors: "邻居", hosts: "已登记", facilities: "设施", pending: "待确认",
      rx_kbps: "↓", tx_kbps: "↑",
      sshbrute_today: "SSH暴破", derp_bj_fail: "DERP京", derp_sh_fail: "DERP沪",
      dns_poison_fail: "DNS污染", intranet_fail: "内网可达", f2b: "fail2ban", pwauth: "密码登录",
      therm_pressure: "热压力",
      egress_primary: "主路", egress_backup: "备路", egress_direct: "直连",
      volumes_declared: "台账卷", volumes_live: "现场卷", sentinel_sampled: "已采样",
      // 2026-12-05 单位站新增指标(文案口径与 hawkui/thresholds.py 的 GROUP_LABELS 一致)
      panic_count_24h: "近 24 小时内核 panic 次数", sshkey_perm_bad: "SSH 授权层权限/属主哨兵",
      ts_gui_only: "Tailscale 形态哨兵", ts_mode: "Tailscale 运行形态",
      ts_running: "Tailscale 是否在运行",
      swap_total_mb: "交换空间总量 MB", swap_free_mb: "交换空间剩余 MB",
      oom_kills_total: "OOM 累计次数",
      sshkey_mode: "SSH 授权文件权限位", sshdir_mode: "SSH 目录权限位",
      sshhome_mode: "SSH 家目录权限位",
    };
    /* 卡片短名层: 窄卡放不下完整句(12-05 长名对齐 thresholds.py 是给管理页的),
       卡内用 2-6 字短版, 全名走 title 悬浮 —— 两层各服务各的密度 */
    const DOM_METRIC_SHORTS = {
      panic_count_24h: "Panic 24h", sshkey_perm_bad: "SSH授权哨兵",
      ts_gui_only: "TS形态", ts_mode: "TS形态", ts_running: "TS运行",
      swap_total_mb: "Swap总量", swap_free_mb: "Swap剩余",
      oom_kills_total: "OOM累计",
      sshkey_mode: "SSH权限位", sshdir_mode: "SSH目录位", sshhome_mode: "家目录位",
    };
    const domMetricShort = m => DOM_METRIC_SHORTS[m] || domMetricName(m);
    /* 指标排序: 告警置顶(crit→warn→stale→none→ok) —— 扫视锚点落在异常上 */
    const DOM_METRIC_RANK = { crit: 0, warn: 1, stale: 2, none: 3, ok: 4 };
    const domSortedMetrics = o => Object.entries(o?.metrics || {})
      .map(([key, m]) => ({ ...m, key, metric: m.metric || key }))
      .filter(m => m.collected)
      .sort((a, b) => (DOM_METRIC_RANK[a.status] ?? 9) - (DOM_METRIC_RANK[b.status] ?? 9));
    /* 零值哨兵降淡: 0 次 panic / 0 暴破 / 权限正常 —— 正常是背景 */
    const domMetricCalm = m => m && (m.value === 0 || m.value === "0" || m.label === "0" || m.label === "否" || m.label === "正常");
    // 卷用量的键名带挂载点(vol_<BASE>_used_pct)—— 显示成"卷 BASE"
    const domMetricName = m => {
      if (DOM_METRIC_NAMES[m]) return DOM_METRIC_NAMES[m];
      if (typeof m === "string" && m.startsWith("vol_") && m.endsWith("_used_pct")) {
        return "卷 " + m.slice(4, -9);
      }
      return m;
    };
    // 卷容量(台账声明的 size_bytes)—— 让"8.3 MB 的适配器小卷 81% 已用"这种一眼可辨
    const domSizeText = bytes => {
      const n = Number(bytes);
      if (!isFinite(n) || n <= 0) return "";
      const units = ["B", "KB", "MB", "GB", "TB"];
      let i = 0, v = n;
      while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
      return (i === 0 ? v.toFixed(0) : v.toFixed(v >= 100 ? 0 : 1)) + " " + units[i];
    };
    /* 域内分布带: 比例而不是数字 —— 一眼看出这域里坏的比例 */
    const domShare = kind => {
      const s = currentDomain.value?.summary;
      const total = s?.total || 0;
      if (!total) return 0;
      return ((s[kind] || 0) / total) * 100;
    };
    /* 对象按状态分组: 异常在最上面。同一组内按名字排, 免得每刷新位置乱跳。 */
    const DOM_GROUP_ORDER = [
      { key: "crit", label: "异常" },
      { key: "warn", label: "关注" },
      { key: "stale", label: "数据过期" },
      { key: "none", label: "未采集" },
      { key: "ok", label: "正常" },
    ];
    const domGroups = computed(() => {
      const objs = currentDomain.value?.objects || [];
      return DOM_GROUP_ORDER.map(g => ({
        key: g.key,
        label: g.label,
        objects: objs.filter(o => (o.status || "ok") === g.key)
          .sort((a, b) => String(a.name || a.id).localeCompare(String(b.name || b.id))),
      }));
    });
    /* 余量: 离阈值线还有多远 —— 比裸数值更接近运维真正要问的问题。
       阈值取前端已加载的 thresholds(与告警同源), 只对百分比类指标有意义
       (热压力是级别不是百分比)。 */
    const domMarginText = (metric, m) => {
      if (!m || typeof m.value !== "number") return "";
      if (!PCT_METRICS.has(metric)) return "";
      const t = thresholdFor(metric);
      if (!t) return "";
      const left = t.value - m.value;
      if (left < 0) return "越 " + Math.abs(Math.round(left)) + "%";
      return "余 " + Math.round(left) + "%";
    };
    /* 观察卡 mini 条: 百分比类指标给条宽, 其他量纲不给(不硬套) */
    const domBarPct = (metric, m) => {
      if (!m || typeof m.value !== "number" || !PCT_METRICS.has(metric)) return null;
      return String(Math.max(2, Math.min(100, m.value))) + "%";
    };
    const domThresholdText = metric => {
      const t = thresholdFor(metric);
      return t ? `阈值 ${t.value}` : "";
    };
    const domMarginClass = (metric, m) => {
      if (!m || typeof m.value !== "number") return "";
      if (!PCT_METRICS.has(metric)) return "";
      const t = thresholdFor(metric);
      if (!t) return "";
      const left = t.value - m.value;
      if (left < 0) return "over";
      if (left <= 10) return "tight";
      return "";
    };
    let domainsTimer = null;
    function syncDomainsPolling() {
      clearInterval(domainsTimer);
      domainsTimer = null;
      if (tab.value !== "domains") return;
      loadDomains();
      domainsTimer = setInterval(loadDomains, 30000);
    }
    watch(tab, syncDomainsPolling);
    const topoLanes = computed(() => {
      const groups = new Map();
      for (const n of topoVisible.value) {
        const zone = n.zone in ZONE_RING ? n.zone : "unmanaged";
        if (!groups.has(zone)) groups.set(zone, []);
        groups.get(zone).push(n);
      }
      return ZONE_RING_ORDER.filter(z => groups.has(z)).map(zone => {
        const nodes = groups.get(zone).slice().sort((a, b) =>
          (TIER_RANK[a.tier] ?? 3) - (TIER_RANK[b.tier] ?? 3)
          || String(a.name || "").localeCompare(String(b.name || ""), "zh"));
        const relays = new Map();
        for (const n of nodes) {
          const r = topoRelayMap.value.get(n.id);
          if (r) relays.set(r, (relays.get(r) || 0) + 1);
        }
        return {
          zone, label: zoneName(zone), color: zoneColor(zone), nodes,
          online: nodes.filter(n => REACHABLE_STATUSES.has(n.status)).length,
          bad: nodes.filter(n => ["crit", "warn"].includes(statusPill(n))).length,
          idle: nodes.filter(n => statusPill(n) === "idle").length,
          relayText: [...relays.entries()].map(([r, c]) => `${topoRelayLabel(r)} ${c}`).join(" · "),
        };
      });
    });
    const topoObserverLabel = computed(() => {
      const t = lastTopo.value;
      if (!t) return "—";
      const observer = t.observer || t.hub;
      const n = t.nodes.find(x => x.id === observer);
      return n ? (n.name || n.id) : (observer || "—");
    });
    const topoHubLabel = computed(() => {
      const t = lastTopo.value;
      if (!t) return "—";
      const n = t.nodes.find(x => x.id === t.hub);
      return n ? (n.name || n.id) : (t.hub || "—");
    });
    const topoTone = (v, warn, crit) => (v == null ? "" : v >= crit ? "crit" : v >= warn ? "warn" : "");
    watch(topoView, v => {
      if (v !== "graph" || !topoChart) return;
      nextTick(() => {
        topoChart.resize();
        if (lastTopo.value) renderTopo(lastTopo.value);
      });
    });
    let topoPending = null;
    /* 拓扑读失败或快照未知时, 旧图不能被当作当前拓扑: 给显式降级态, 不静默留旧图。 */
    const topoUnavailable = ref(false);
    const topoObservedAt = ref(null);
    const topoStale = computed(() => overviewSnapshotUnknown.value
      || topoUnavailable.value
      || (topoObservedAt.value !== null && freshnessClock.value / 1000 - topoObservedAt.value > 120));
    function renderTopoSoon() { clearTimeout(topoPending); topoPending = setTimeout(loadTopo, 400); }
    async function loadTopo() {
      let payload = null;
      try {
        const r = await fetch("/api/topology");
        if (r.ok === false) throw new Error(`topology ${r.status}`);   // 真实 Response 必有 ok 布尔
        const body = await r.json();
        if (!body || !Array.isArray(body.nodes)) throw new Error("topology malformed");
        payload = body;
      } catch {
        /* 读取失败: 保留旧图作参考, 但标为不可用; 下个 tick 重试。渲染异常不算读取失败。 */
        topoUnavailable.value = true;
        loadNetwork();
        return;
      }
      topoUnavailable.value = false;
      topoObservedAt.value = Date.now() / 1000;
      renderTopo(payload);
      loadNetwork();
    }
    /* 网络设施层: 路由器/交换机/AP 不进机器清单(清单是有版本的台账, 设备会漂),
     * 由采集中枢现场发现 —— ARP 邻居 / 默认路由 / ping 存活 / 管理口 四路交叉。 */
    async function loadNetwork() {
      try {
        const r = await fetch("/api/network");
        if (r.ok === false) throw new Error(`network ${r.status}`);
        const body = await r.json();
        if (!body || typeof body !== "object") throw new Error("network malformed");
        netLayer.value = expireNetworkLayer(body, Date.now());
      } catch { netLayer.value = null; }
    }
    /* 现场层可用 = 有数据、state 为 FRESH、未过期。不可用时侧栏计数不得给具体数字。 */
    const netLayerFresh = computed(() => {
      const layer = netLayer.value;
      if (!layer || layer.state !== "FRESH") return false;
      const observed = layer.observed_at;
      const ttl = layer.ttl_seconds;
      const now = freshnessClock.value / 1000;
      if (!Number.isFinite(observed) || observed <= 0 || !Number.isFinite(ttl) || ttl <= 0) return false;
      return now < observed + ttl;
    });
    const NET_KIND_LABELS = {
      gateway: "默认网关", managed: "管理型设备", unregistered: "待确认设备",
      host: "已登记机器", self: "采集中枢本机",
      facility: "已登记设施", facility_offline: "已登记设施",
    };
    /* 设施类型标签按清单登记的 kind 取(路由器/交换机/无线 AP/随身 WiFi …),
     * 不按现场表现猜 —— 现场只回答"在不在、通不通", 不回答"是什么设备"。 */
    const FACILITY_KIND_LABELS = {
      router: "路由器", switch: "交换机", ap: "无线 AP", mifi: "随身 WiFi",
      cpe: "运营商网关", firewall: "防火墙", repeater: "无线中继", nas: "网络存储",
    };
    const netDeviceLabel = d => {
      if (!d) return "设备";
      return FACILITY_KIND_LABELS[d.facility_kind] || NET_KIND_LABELS[d.kind] || d.kind || "设备";
    };
    /* 清单登记但现场没看见 ⇒ 明说"现场未见", 不混同于"无响应"。 */
    const netDeviceState = d => {
      if (!d) return "—";
      if (d.kind === "facility_offline") return "现场未见";
      if (!netLayerFresh.value) return "未知（观测已过期）";
      return d.alive ? "在线" : "无响应";
    };
    /* 设施层只呈现"不是机器"的那部分: 网关 / 管理型设备 / 待确认设备 / 已登记设施。
     * 已登记的机器在站点泳道里已经有一格, 这里再列一遍就是重复。 */
    const netFacilityDevices = computed(() => (netLayer.value?.devices || [])
      .filter(d => d.kind === "gateway" || d.kind === "managed" || d.kind === "unregistered"
                || d.kind === "facility" || d.kind === "facility_offline"));
    /* 表格排序: 需要处置的排前面(已登记却没现身 > 待确认 > 管理型 > 网关 > 其它),
       同一类内按 IP 排 —— 表格的价值就在于顺序稳定、一眼扫完。 */
    const NET_KIND_ORDER = { facility_offline: 0, unregistered: 1, managed: 2, gateway: 3, facility: 4 };
    const netDeviceRows = computed(() => netFacilityDevices.value.slice().sort((a, b) => {
      const ka = NET_KIND_ORDER[a.kind] ?? 9, kb = NET_KIND_ORDER[b.kind] ?? 9;
      if (ka !== kb) return ka - kb;
      return String(a.ip).localeCompare(String(b.ip), undefined, { numeric: true });
    }));
    const netFacilityCount = computed(() => (netLayer.value?.devices || [])
      .filter(d => d.kind === "facility" || d.kind === "facility_offline").length);
    const netSegmentText = computed(() => {
      const segs = netLayer.value?.segments || [];
      if (!segs.length) return "—";
      return segs.map(s => s.net || s.cidr).join(" · ");
    });
    const netGatewayText = computed(() => {
      const gws = (netLayer.value?.gateways || []).map(g => g.ip);
      return gws.length ? gws.join(" · ") : "—";
    });
    const netUnregisteredCount = computed(() => (netLayer.value?.unregistered || []).length);
    /* 选中机器的 LAN 位置: 把机器层与网络设施层接上(在哪条网段、出口网关是谁) */
    const topoSelectedLanInfo = computed(() => {
      const sel = topoSelected.value;
      const layer = netLayer.value;
      if (!sel || !layer) return null;
      for (const ip of (sel.lan_ips || [])) {
        const dev = (layer.devices || []).find(d => d.ip === ip);
        if (!dev) continue;
        const seg = (layer.segments || []).find(s => s.iface === dev.iface);
        return { ip, segment: seg ? (seg.net || seg.cidr) : (dev.segment || ""), gateway: seg?.gateway || null };
      }
      return null;
    });
    function radialLayout(nodes, hubId) {
      const buckets = new Map();
      for (const n of nodes) {
        if (n.id === hubId) continue;
        const zone = n.zone in ZONE_RING ? n.zone : "unmanaged";
        if (!buckets.has(zone)) buckets.set(zone, []);
        buckets.get(zone).push(n);
      }
      const order = ZONE_RING_ORDER.filter(z => buckets.has(z));
      const pos = new Map();
      if (hubId) pos.set(hubId, { x: 0, y: 0, angle: 0 });
      const PER_RING = 10;   // 每个子环最多 10 个节点 —— 再多标签就会互相压
      order.forEach((zone, zi) => {
        const list = buckets.get(zone);
        const base = ZONE_RING[zone];
        const offset = zi * 0.41;
        list.forEach((n, i) => {
          const ring = Math.floor(i / PER_RING);
          const inRing = Math.min(PER_RING, list.length - ring * PER_RING);
          const idx = i % PER_RING;
          const angle = offset + (idx / inRing) * Math.PI * 2;
          const radius = base + ring * 0.09;
          pos.set(n.id, { x: Math.cos(angle) * radius, y: Math.sin(angle) * radius, angle });
        });
      });
      return pos;
    }
    /* 标签按象限向外甩，避免同心环上的标签互相压 */
    const labelPosition = angle => {
      const deg = ((angle * 180 / Math.PI) + 360) % 360;
      if (deg < 45 || deg >= 315) return "right";
      if (deg < 135) return "top";
      if (deg < 225) return "left";
      return "bottom";
    };
    function renderTopo(t) {
      const el = document.getElementById("topoChart");
      if (!el || !t.nodes) return;
      if (!topoChart) {
        topoChart = echarts.init(el);
        if (typeof topoChart.on === "function") {
          topoChart.on("click", params => {
            if (params.dataType !== "scatter") return;
            const meta = params.data?.meta;
            if (meta) topoSelected.value = meta;
          });
        }
      }
      const counts = new Map();
      for (const n of t.nodes) counts.set(n.zone, (counts.get(n.zone) || 0) + 1);
      topoZones.value = [...counts.entries()].map(([zone, count]) => ({ zone, count }))
        .sort((a, b) => ZONE_RING_ORDER.indexOf(a.zone) - ZONE_RING_ORDER.indexOf(b.zone));
      lastTopo.value = t;
      const pos = radialLayout(t.nodes, t.observer || t.hub);
      const tierSize = { T0: 32, T1: 24, T2: 17, "?": 15 };
      topoLinkCount.value = t.links?.length || 0;
      // tailnet 不可用时后端给 null(读不到 ≠ 没有)⇒ 显示"不可用", 不许折成 0 peer
      topoPeerCount.value = (t.tailnet_peers === null || t.tailnet_peers === undefined)
        ? '不可用' : t.tailnet_peers;
      const linkData = t.links.map(l => {
        const a = pos.get(l.source), b = pos.get(l.target);
        if (!a || !b) return null;
        const isHubEdge = l.source === t.hub || l.target === t.hub;
        return {
          coords: [[a.x, a.y], [b.x, b.y]],
          lineStyle: isHubEdge
            ? { color: "#4F46E5", width: 2.2 }
            : l.relay === "direct"
              ? { color: "#8fa1b5", width: 1.6 }
              : { color: "#aebccd", width: 1.2, type: "dashed" },
        };
      }).filter(Boolean);
      const nodeData = t.nodes.map(n => {
        const p = pos.get(n.id) || { x: 0, y: 0, angle: 0 };
        const isHub = n.id === t.hub;
        return {
          value: [p.x, p.y],
          symbol: isHub ? "roundRect" : "circle",
          symbolSize: isHub ? [78, 34] : (tierSize[n.tier] || 15),
          itemStyle: {
            color: n.zone === "unmanaged" ? "#8fa1b5" : zoneColor(n.zone),
            borderColor: STATUS_COLORS[n.status] || "#64748b",
            borderWidth: 3,
            borderType: n.on_tailnet ? "solid" : "dashed",
            shadowBlur: isHub ? 22 : 0,
            shadowColor: isHub ? "rgba(88,166,255,.55)" : "transparent",
          },
          label: { position: labelPosition(p.angle) },
          meta: n,
        };
      });
      /* 无边可画时（Tailnet 未接入）不硬凑"网络图"——改成站点分布树图，
       * 按站点分组、颜色表达状态，可读性远高于没有连线的散点图。 */
      if (!linkData.length) {
        // ECharts 5.5 的 treemap 不绘制分组标题 → 改用【扁平树图 + 站点色描边】分组，
        // 站点维度的计数与筛选交给上方的 HTML 站点分布条（见 topoZoneStats）。
        const shown = topoZoneFilter.value
          ? t.nodes.filter(n => (n.zone in ZONE_RING ? n.zone : "unmanaged") === topoZoneFilter.value)
          : t.nodes;
        // 按站点排序 → 同一站点的瓦片在树图里相邻，描边色区块连成一片可读
        const ordered = [...shown].sort((a, b) =>
          ZONE_RING_ORDER.indexOf(a.zone in ZONE_RING ? a.zone : "unmanaged")
          - ZONE_RING_ORDER.indexOf(b.zone in ZONE_RING ? b.zone : "unmanaged")
          || String(a.id).localeCompare(String(b.id)));
        const items = ordered.map(n => {
          const zone = n.zone in ZONE_RING ? n.zone : "unmanaged";
          return {
            name: n.name,
            value: 1,
            meta: n,
            itemStyle: {
              color: STATUS_COLORS[n.status] || "#64748b",
              borderColor: zoneColor(zone),
              borderWidth: 2,
            },
          };
        });
        topoChart.setOption({
          tooltip: { trigger: "item", formatter: topoTooltipFormatter() },
          series: [{
            type: "treemap",
            roam: false,
            nodeClick: false,
            breadcrumb: { show: false },
            left: 0, right: 0, top: 0, bottom: 0,
            width: "100%", height: "100%",
            itemStyle: { borderColor: "rgba(8,12,20,.5)", borderWidth: 1, gapWidth: 2 },
            label: { show: true, fontSize: 12, color: "#0b1220", overflow: "truncate", ellipsis: "…" },
            data: items,
          }],
        }, true);
        return;
      }
      topoChart.setOption({
        grid: { left: 36, right: 36, top: 36, bottom: 36 },
        xAxis: { type: "value", min: -1.14, max: 1.14, show: false },
        yAxis: { type: "value", min: -1.14, max: 1.14, show: false },
        tooltip: {
          trigger: "item",
          formatter: topoTooltipFormatter(),
        },
        series: [
          { type: "lines", coordinateSystem: "cartesian2d", polyline: false, data: linkData, silent: true, z: 1 },
          {
            type: "scatter", coordinateSystem: "cartesian2d", data: nodeData, z: 3,
            /* 标签用短 ID(单元节点 01 / cloud-vps-06), 完整名留给 tooltip 与选中态 ——
             * 38 台机的长中文名挤在一起必然互相压。hideOverlap 是最后一道保险。 */
            labelLayout: { hideOverlap: true },
            emphasis: {
              label: { show: true, color: "#37475d", fontSize: 12, formatter: p => p.data.meta.name },
            },
            label: {
              show: true, distance: 6, fontSize: 12, color: "#37475d",
              width: 120, overflow: "truncate", ellipsis: "…",
              formatter: p => p.data.meta.access_name || p.data.meta.id,
            },
          },
        ],
      }, true);
    }
    const selectTopoNode = node => { topoSelected.value = node; };
    function openTopoDetail() {
      const sel = topoSelected.value;
      if (!sel) return;
      const host = hosts.value.find(h => h.id === sel.id);
      if (host) openHost(host);
    }

    /* ── 舰队趋势（只读聚合端点） ── */
    async function loadFleetTrend() {
      fleetTrendState.value = "loading";
      try {
        const r = await fetch("/api/fleet/trend?hours=24");
        if (!r.ok) throw new Error("trend unavailable");
        const data = await r.json();
        fleetTrend.value = data;
        fleetTrendState.value = "ok";
        await nextTick();
        drawFleetTrend(data);
      } catch {
        fleetTrend.value = null;
        fleetTrendState.value = "error";
      }
    }
    function drawFleetTrend(data) {
      const el = document.getElementById("fleetTrend");
      if (!el || !data || !data.ts?.length) return;
      if (!fleetChart) fleetChart = echarts.init(el);
      const x = data.ts.map(fmtTs);
      const mk = (name, values, color) => ({
        type: "line", name, data: values, showSymbol: false, smooth: true,
        lineStyle: { width: 1.6, color }, itemStyle: { color },
      });
      /* y 轴贴着数据走: 固定 0~100 会让 20~65 的波动压在中间三分之一, 读不出形状。
         下限用 dataMin 再兜一个 0, 上限按 10% 取整并封顶 100。 */
      fleetChart.setOption({
        grid: { left: 38, right: 44, top: 14, bottom: 40 },
        dataZoom: [{ type: "inside", zoomOnMouseWheel: false, zoomOnDrag: true, moveOnMouseWheel: false }],
        legend: {
          data: ["CPU p50", "CPU p95", "内存 p50", "内存 p95", "采样台数"],
          bottom: 0, left: "center", itemGap: 14,
          textStyle: { fontSize: 11, color: "#46586e" }, itemHeight: 8, itemWidth: 14,
        },
        tooltip: { trigger: "axis", textStyle: { fontSize: 12 } },
        xAxis: { type: "category", data: x, axisLabel: { fontSize: 11, color: "#46586e" }, axisLine: { lineStyle: { color: "#c2cfdc" } } },
        yAxis: [
          {
            type: "value", name: "%", min: v => Math.max(0, Math.floor((v.min - 5) / 5) * 5),
            max: v => Math.min(100, Math.ceil(v.max / 5) * 5),
            nameTextStyle: { fontSize: 11, color: "#46586e" },
            axisLabel: { fontSize: 11, color: "#46586e" },
            splitLine: { lineStyle: { color: "rgba(148,178,214,.08)" } },
          },
          {
            type: "value", name: "台", nameTextStyle: { fontSize: 11, color: "#46586e" },
            axisLabel: { fontSize: 11, color: "#46586e" }, splitLine: { show: false }, position: "right",
          },
        ],
        series: [
          mk("CPU p50", data.cpu_used_pct?.p50, "#4aa8e8"),
          mk("CPU p95", data.cpu_used_pct?.p95, "#1f72bd"),
          mk("内存 p50", data.mem_used_pct?.p50, "#8b72d8"),
          mk("内存 p95", data.mem_used_pct?.p95, "#6f55c4"),
          { ...mk("采样台数", data.sampled, "#37c98a"), yAxisIndex: 1, areaStyle: { opacity: .04 } },
        ],
      }, true);
    }

    /* ── 远程命令执行 ── */
    function previewExec() {
      clearTimeout(previewTimer);
      if (!exec.command.trim()) { execPreview.value = null; return; }
      previewTimer = setTimeout(async () => {
        try {
          const r = await fetch("/api/exec/preview", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ command: exec.command.trim() }),
          });
          execPreview.value = await r.json();
          if (typeof execPreview.value.enabled === "boolean") execEnabled.value = execPreview.value.enabled;
        } catch { execPreview.value = null; }
      }, 250);
    }
    async function readExecGate() {
      try {
        const r = await fetch("/api/exec/preview", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ command: "" }),
        });
        const d = await r.json();
        execPreview.value = { allowed: false, patterns: d.patterns || [], enabled: d.enabled };
        execEnabled.value = typeof d.enabled === "boolean" ? d.enabled : null;
      } catch { execEnabled.value = null; }
    }
    async function runExec() {
      if (!confirm(`确认在 ${exec.host} 上执行:\n$ ${exec.command}\n\n该操作会通过 SSH 在远程机器运行命令。`)) return;
      exec.busy = true; exec.result = null;
      try {
        const r = await fetch("/api/exec", {
          method: "POST", headers: { "Content-Type": "application/json", "X-Hawk-Token": exec.token },
          body: JSON.stringify({ host: exec.host, command: exec.command.trim() }),
        });
        exec.result = await r.json();
        if (r.status !== 200) exec.result = { ...exec.result, exit: -1 };
      } catch (e) {
        exec.result = { exit: -1, output: String(e), command: exec.command, host: exec.host, ts: Date.now() / 1000 };
      } finally { exec.busy = false; }
    }

    /* ── 阈值配置: 写回 hub 的 config/thresholds.toml(唯一事实源) ── */
    async function saveThresholds() {
      thBusy.value = true; thMsg.value = "";
      try {
        const groups = thGroups.value.filter(g => g.editable)
          .map(g => ({ group: g.group, warn: g.warn, crit: g.crit }));
        const r = await fetch("/api/alerts-config", {
          method: "PUT", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ groups, token: exec.token }),
        });
        const j = await r.json();
        thMsg.value = r.ok ? `✓ ${j.note || "已写入 hub"}` : `✗ ${j.error}`;
        if (r.ok) {
          if (j.groups) thGroups.value = j.groups;
          if (j.thresholds) thresholds.value = j.thresholds;
        }
      } catch (e) { thMsg.value = "✗ " + e; } finally { thBusy.value = false; }
    }

    /* ── 总览服务健康（轮询语义为既有契约，保持不变） ── */
    let serviceHealthTimer = null;
    let serviceHealthRequest = null;
    let roleHealthSeen = false;
    let unitServiceHealthSeen = false;
    let x99EndpointSeen = false;
    let x99StorageSeen = false;
    let shadowCoverageSeen = false;
    let configBackupSeen = false;
    let listenerInventorySeen = false;
    let serviceIncidentsSeen = false;
    function unavailableServiceHealth() {
      const unavailable = { state: "UNAVAILABLE" };
      if (roleHealthSeen) unavailable.role_health = { state: "UNAVAILABLE" };
      if (unitServiceHealthSeen) unavailable.unit_service_health = { state: "UNAVAILABLE" };
      if (x99EndpointSeen) unavailable.x99_pve_endpoint = { state: "UNAVAILABLE" };
      if (x99StorageSeen) unavailable.x99_storage = { state: "UNAVAILABLE" };
      if (shadowCoverageSeen) unavailable.shadow_coverage = { state: "UNAVAILABLE" };
      if (configBackupSeen) unavailable.config_backup = { state: "UNAVAILABLE" };
      if (listenerInventorySeen) unavailable.listener_inventory = { state: "UNAVAILABLE" };
      if (serviceIncidentsSeen) {
        unavailable.service_incidents = { mode: "shadow", ledger_status: "UNAVAILABLE", source: { status: "UNKNOWN" } };
      }
      return unavailable;
    }
    async function loadServiceHealth() {
      if (tab.value !== "overview" || serviceHealthRequest) return;
      serviceHealthClock.value = Date.now();
      const request = new AbortController();
      serviceHealthRequest = request;
      const timeout = setTimeout(() => request.abort(), 10000);
      try {
        const response = await fetch("/api/service-health", { cache: "no-store", signal: request.signal });
        if (!response.ok) throw new Error("Service health unavailable");
        const snapshot = await response.json();
        if (request !== serviceHealthRequest) return;
        if (snapshot?.role_health) roleHealthSeen = true;
        if (snapshot?.unit_service_health) unitServiceHealthSeen = true;
        if (snapshot?.x99_pve_endpoint) x99EndpointSeen = true;
        if (snapshot?.x99_storage) x99StorageSeen = true;
        if (snapshot?.shadow_coverage) shadowCoverageSeen = true;
        if (snapshot?.config_backup) configBackupSeen = true;
        if (snapshot?.listener_inventory) listenerInventorySeen = true;
        if (snapshot?.service_incidents) serviceIncidentsSeen = true;
        const nextServiceHealth = ["FRESH", "STALE", "DISABLED"].includes(snapshot?.state)
          || (snapshot?.state === "UNAVAILABLE"
            && (snapshot.role_health || snapshot.service_incidents || snapshot.unit_service_health
              || snapshot.shadow_coverage || snapshot.config_backup || snapshot.listener_inventory
              || snapshot.unit_endpoint_health || snapshot.unit_endpoint_alerts || snapshot.m4_shadow_diagnostics
              || snapshot.derp_relay_health || snapshot.respire_backup || snapshot.x99_pve_endpoint || snapshot.x99_storage))
          ? snapshot : unavailableServiceHealth();
        serviceHealthClock.value = Date.now();
        serviceHealth.value = expireServiceHealth(nextServiceHealth, serviceHealthClock.value);
        if (x99EndpointSeen && !serviceHealth.value.x99_pve_endpoint) {
          serviceHealth.value = { ...serviceHealth.value, x99_pve_endpoint: { state: "UNAVAILABLE" } };
        }
        if (x99StorageSeen && !serviceHealth.value.x99_storage && serviceHealth.value.state !== "DISABLED") {
          serviceHealth.value = { ...serviceHealth.value, x99_storage: { state: "UNAVAILABLE" } };
        }
        if (unitServiceHealthSeen && !serviceHealth.value.unit_service_health) {
          serviceHealth.value = { ...serviceHealth.value, unit_service_health: { state: "UNAVAILABLE" } };
        }
        if (shadowCoverageSeen && !serviceHealth.value.shadow_coverage) {
          serviceHealth.value = { ...serviceHealth.value, shadow_coverage: { state: "UNAVAILABLE" } };
        }
        if (configBackupSeen && !serviceHealth.value.config_backup) {
          serviceHealth.value = { ...serviceHealth.value, config_backup: { state: "UNAVAILABLE" } };
        }
        if (listenerInventorySeen && !serviceHealth.value.listener_inventory) {
          serviceHealth.value = { ...serviceHealth.value, listener_inventory: { state: "UNAVAILABLE" } };
        }
      } catch {
        if (request === serviceHealthRequest) serviceHealth.value = unavailableServiceHealth();
      } finally {
        clearTimeout(timeout);
        if (request === serviceHealthRequest) serviceHealthRequest = null;
      }
    }
    function syncServiceHealthPolling() {
      clearInterval(serviceHealthTimer);
      if (tab.value !== "overview") return;
      loadServiceHealth();
      serviceHealthTimer = setInterval(loadServiceHealth, 30000);
    }
    watch(tab, syncServiceHealthPolling);

    /* ── URL 深链与同步 ── */
    // 离线合同测试的 vm 上下文里没有 URLSearchParams —— 用安全降级而不是直接 new。
    const urlParams = () => {
      try {
        if (typeof URLSearchParams !== "undefined" && location && location.search != null) {
          return new URLSearchParams(location.search);
        }
      } catch { /* 忽略 */ }
      return { get: () => null };
    };
    const buildParams = () => {
      try {
        if (typeof URLSearchParams !== "undefined") return new URLSearchParams();
      } catch { /* 忽略 */ }
      const map = new Map();
      return {
        set: (k, v) => map.set(k, v),
        toString: () => [...map.entries()].map(([k, v]) => `${k}=${encodeURIComponent(v)}`).join("&"),
      };
    };
    function readUrlState() {
      const q = urlParams();
      return {
        tab: q.get("tab"), host: q.get("host"), range: q.get("range"),
        focus: q.get("focus"), group: q.get("group"), obs: q.get("obs"),
        view: q.get("view"), dom: q.get("dom"),
      };
    }
    function syncUrl() {
      try {
        const q = buildParams();
        if (tab.value !== "overview") q.set("tab", tab.value);
        if (filter.status === "problem") q.set("focus", "attention");
        else if (filter.status === "transient") q.set("focus", "transient");
        if (group.value !== "none") q.set("group", group.value);
        if (detail.value) q.set("host", detail.value.id);
        if (detailRange.value !== 24) q.set("range", String(detailRange.value));
        if (topoView.value !== "sites") q.set("view", topoView.value);
        if (domainKey.value !== "compute") q.set("dom", domainKey.value);
        const qs = q.toString();
        const h = globalThis.history;
        if (!h || typeof h.replaceState !== "function") return;
        h.replaceState(null, "", qs ? `?${qs}` : location.pathname);
      } catch { /* URL 同步失败不影响主流程 */ }
    }
    watch([tab, detail, group, detailRange, () => filter.status, topoView], syncUrl);
    watch(detailRange, () => { if (detail.value) drawDetailCharts(detail.value.id); });

    /* ── 生命周期 ── */
    /* 观察域 tablist: 与主 tab 同规则 —— 方向键/Home/End 移动并聚焦, 不劫持输入。 */
    const onDomTabKeydown = (event, currentKey) => {
      const list = domainList.value || [];
      const index = list.findIndex(d => d.key === currentKey);
      const count = list.length;
      if (index < 0 || count < 2) return;
      const targetIndex = event.key === "ArrowRight" ? (index + 1) % count
        : event.key === "ArrowLeft" ? (index - 1 + count) % count
          : event.key === "Home" ? 0
            : event.key === "End" ? count - 1
              : -1;
      if (targetIndex < 0) return;
      event.preventDefault();
      domainKey.value = list[targetIndex].key;
      document.getElementById("dom-tab-" + list[targetIndex].key)?.focus();
    };
    const onTabKeydown = (event, currentTab) => {
      const tabs = ["center", "overview", "topology", "domains", "admin"];
      const index = tabs.indexOf(currentTab);
      const targetIndex = event.key === "ArrowRight" ? (index + 1) % tabs.length
        : event.key === "ArrowLeft" ? (index - 1 + tabs.length) % tabs.length
          : event.key === "Home" ? 0
            : event.key === "End" ? tabs.length - 1
              : -1;
      if (targetIndex < 0) return;
      event.preventDefault();
      tab.value = tabs[targetIndex];
      document.getElementById("tab-" + tabs[targetIndex])?.focus();
    };
    const onKeydown = e => {
      const tag = (e.target?.tagName || "").toUpperCase();
      const typing = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || e.target?.isContentEditable;
      if (e.key === "Escape") {
        if (obsOpen.value) obsOpen.value = false;
        else if (detail.value) closeHost();
        return;
      }
      if (typing) return;                       /* 输入中只放行 Esc, 其余快捷键不劫持打字 */
      if (detail.value) {
        /* 详情模态打开时只有 ←/→ 换机; 其余全局快捷键不得抢焦点或切走 tab。 */
        if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
          e.preventDefault();
          detailHostNav(e.key === "ArrowLeft" ? -1 : 1);
        }
        return;
      }
      if (e.key === "/") {
        const q = document.querySelector("input.search") || document.querySelector(".topo-search");
        if (q) { e.preventDefault(); q.focus(); q.select?.(); }
        return;
      }
      if (["1", "2", "3", "4", "5"].includes(e.key)) {
        const tabs = ["center", "overview", "topology", "domains", "admin"];
        tab.value = tabs[Number(e.key) - 1];
        document.getElementById("tab-" + tabs[Number(e.key) - 1])?.focus();
        return;
      }
    };
    onMounted(async () => {
      centerFreshnessTimer = setInterval(() => { centerFreshnessClock.value = Date.now(); }, 1000);
      freshnessTimer = setInterval(() => {
        freshnessClock.value = Date.now();
        /* 服务健康样本按自身 ttl 在本地即时过期, 不等下一次轮询覆盖成 STALE。 */
        serviceHealthClock.value = freshnessClock.value;
        serviceHealth.value = expireServiceHealth(serviceHealth.value, serviceHealthClock.value);
        const elapsed = fleetSnapshotAt.value === null ? null : Math.max(0, Date.now() / 1000 - fleetSnapshotAt.value / 1000);
        age.value = elapsed;
        const currentAge = host => projectedObservationAge(host);
        const ttl = fleetStaleAfter.value;
        const knownCurrent = hosts.value.filter(host => typeof host.observation_age_s === "number" && currentAge(host) <= ttl && !host.carried_forward).length;
        stale.value = dataState.value !== "KNOWN" || elapsed === null || elapsed > ttl || knownCurrent === 0
          || !isFleetSnapshotFresh(fleetSnapshotAt.value, elapsed, hosts.value, Date.now(), ttl);
      }, 1000);
      const url = readUrlState();
      if (url.tab && ["center", "overview", "topology", "domains", "admin"].includes(url.tab)) tab.value = url.tab;
      if (url.view && ["sites", "graph"].includes(url.view)) topoView.value = url.view;
      if (url.dom && ["compute", "storage", "network"].includes(url.dom)) domainKey.value = url.dom;
      if (url.group && ["none", "zone", "tier"].includes(url.group)) group.value = url.group;
      if (url.focus === "attention") filter.status = "problem";
      else if (url.focus === "transient") filter.status = "transient";
      if (url.obs === "1") obsOpen.value = true;
      if (url.range) {
        const hours = Number(url.range);
        if (detailRanges.some(r => r.hours === hours)) detailRange.value = hours;
      }

      syncServiceHealthPolling();
      syncCenterPolling();
      connectWS();
      readExecGate();
      try {
        const r = await fetch("/api/alerts-config");
        const j = await r.json();
        thGroups.value = j.groups || [];
        thresholds.value = j.thresholds || [];
      } catch { /* WS 快照会带 */ }
      loadTopo();
      loadFleetTrend();
      loadCenter();
      fleetTimer = setInterval(() => { if (tab.value === "overview") loadFleetTrend(); }, 60000);
      topoTimer = setInterval(() => { if (tab.value === "topology") loadTopo(); }, 60000);
      syncDomainsPolling();
      window.addEventListener("keydown", onKeydown);
      window.addEventListener("resize", () => {
        if (topoChart) topoChart.resize();
        if (fleetChart) fleetChart.resize();
        Object.values(charts).forEach(c => c && c.resize());
      });

      // 深链：?host=<稳定ID> 直接打开单机详情
      if (url.host) {
        const wait = setInterval(() => {
          const host = hosts.value.find(h => h.id === url.host);
          if (host) { clearInterval(wait); openHost(host); }
        }, 200);
        setTimeout(() => clearInterval(wait), 8000);
      }
    });
    onBeforeUnmount(() => {
      clearInterval(centerFreshnessTimer);
      clearInterval(freshnessTimer);
      clearInterval(serviceHealthTimer);
      clearInterval(domainsTimer);
      const pendingServiceHealth = serviceHealthRequest;
      serviceHealthRequest = null;
      pendingServiceHealth?.abort();
      clearInterval(topoTimer); clearInterval(fleetTimer); clearTimeout(wsTimer); clearTimeout(previewTimer);
      ws && ws.close();
      if (topoChart) topoChart.dispose();
      if (fleetChart) fleetChart.dispose();
      if (typeof window.removeEventListener === "function") window.removeEventListener("keydown", onKeydown);
    });

    return {
      tab, group, wsOk, fmtChangeTs, onTabKeydown, onDomTabKeydown, center, centerState, centerBackup, centerLoading, centerHealth, firingDetail, firingDetailUnavailable, centerAge, centerTs, centerSampleAt, guardBadCount, guardUnknownCount, productEntryGroups, productEntriesStale, entryProbeNote, loadCenter, centerCalls: () => centerCalls, centerInFlight, stale, dataState, overviewSnapshotUnknown: overviewSnapshotUnknown, attentionUnknown: overviewSnapshotUnknown, age, collectorName, hosts, customAlerts, fleetAlerts, thresholds, detail,
      detailRange, detailRanges, historyNote, obsOpen, fleetTrend, fleetTrendState, topoSelected,
      filter, exec, execPreview, execEnabled, thGroups, thBusy, thMsg, thMetrics, chartEls,
      tiers, zones, topoZones, topoLinkCount, topoPeerCount, topoZoneStats, topoZoneFilter,
      setTopoZone, nodeTypeLabels, nodeTypeOptions, hostNodeTypes,
      topoView, topoStatusFilter, topoQuery, topoLanes, topoTotals, topoVisible, topoStale, topoUnavailable, topoObservedAt, loadTopo,
      topoRelayOf, topoRelayStats, topoObserverLabel, topoHubLabel, topoTone,
      topoSelectedLanInfo,
      netLayer, netLayerFresh, netFacilityDevices, netDeviceRows, netDeviceLabel, netDeviceState, netFacilityCount, loadNetwork,
      netSegmentText, netGatewayText, netUnregisteredCount,
      domains, domainKey, domainList, currentDomain, domainsStale, domainsObservedAt, domStatusText, domMetricName, domMetricShort, domMetricCalm, domSortedMetrics, domSizeText,
      domGroups, domShare, domMarginText, domMarginClass, domThresholdText,
      serviceHealth, serviceHealthClock, serviceCheckName, serviceCheckResult, obsTone, obsChips,
      serviceObservation, roleObservation, backupObservation, unitObservation, incidentObservation, unitEndpointObservation,
      deviceDiscovery, taskHub, resilienceOverview, fleetCoverage,
      configBackup, fmtBackupTs, CONFIG_BACKUP_HOSTS, CONFIG_BACKUP_ATTEMPTS, CONFIG_BACKUP_ARCHIVES,
      respireBackup, respireBackupTone, RESPIRE_BACKUP_ARCHIVES, RESPIRE_BACKUP_RECOVERY,
      listenerInventory, listenerNodes, LISTENER_INVENTORY_STATES,
      unitServiceHealth, UNIT_SERVICE_NAMES, UNIT_SERVICE_STATES,
      unitEndpointHealth, UNIT_ENDPOINT_NAMES, UNIT_ENDPOINT_STATES, UNIT_ENDPOINT_REASONS,
      unitEndpointAlerts, x99Endpoint, x99Reasons,
      x99Storage, x99StorageTone, x99DriveNames, x99DriveCounters, x99TestNames, x99TestStates,
      m4ShadowDiagnostics, currentM4ShadowDiagnostics, m4ShadowNodes,
      derpRelayHealth, derpRelayRegions, derpRelayState, DERP_RELAY_RESULTS, DERP_RELAY_MAP_STATES,
      shadowCoverage, currentShadowCoverage, shadowHosts, SHADOW_STATES,
      SHADOW_SAMPLE_STATES, SHADOW_PAIR_STATES, SHADOW_ROUTES,
      serviceIncidents, latestServiceIncident, incidentSourceText, incidentLedgerText, incidentEndpointText, incidentEventTime,
      roleHealth, opsRole, networkRole, roleStateText, roleAttemptText, ROLE_PATHS, ROLE_UNIT_NAMES, ROLE_UNIT_STATES,
      firingAlerts, alertGroups, alertRows, isAggOpen, toggleAgg, actAlert, alertOpMsg, infoFiringAlerts,
      attention, attentionReason, attentionShown, attentionHidden, attentionExpanded,
      thresholdHitCount, thresholdFor, thresholdNote, meterState, statusPill, statusText,
      marginText, marginClass,
      hasMetrics, isExpectedOffline, isNotCollected, isTransient, isFault, isProblem,
      faultCount, transientCount, realDownCount, expectedOfflineCount, notCollectedCount, faultStatusCounts,
      countBy, liveCountBy, liveUpCount, liveMetricBreachCount, liveMetricUnknownCount, liveRelayOnlyCount, liveReachableCount, reachableRatio, liveHostCount, liveSampledHosts, countTier, zoneSummary, zoneLegend, hostBars, domBarPct, filteredHosts, groupedHosts, groupOptions, statusOptions,
      pulseHosts,
      hasFilter, resetFilter, detailKpis, detailBreaches, detailHostNav, hostLabel,
      openHost, closeHost, onModalKeydown, previewExec, runExec, saveThresholds, selectTopoNode, openTopoDetail,
      fmt1, fmt0, pct, fmtK, fmtTs, fmtAge, fmtDur, metricName, zoneName, statusName, zoneColor,
      observationSummary, observationSourceText, observationResultText,
      isFleetSnapshotFresh, projectedObservationAge,
    };
  },
}).mount("#app");
