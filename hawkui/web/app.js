/* HawkUI-Fleet 前端 — Vue3 global build + ECharts,零构建。 */
"use strict";

const { createApp, reactive, ref, computed, watch, nextTick, onMounted, onBeforeUnmount } = Vue;

const METRIC_NAMES = {
  cpu_used_pct: "CPU %", mem_used_pct: "内存 %", disk_used_pct: "磁盘 %",
  load_per_core: "负载/核", swap_used_pct: "Swap %", net_rx_kbps: "下载 kbps",
  net_tx_kbps: "上传 kbps", probe_ms: "探测延迟 ms",
};
const ZONE_NAMES = { home: "家庭", lab: "实验网", cloud: "公网 VPS", mobile: "移动", unmanaged: "未纳管" };
const ZONE_COLORS = { home: "#4cc38a", lab: "#8b7cf6", cloud: "#f5a623", mobile: "#38bdf8", unmanaged: "#64748b", "?": "#94a3b8" };
const STATUS_NAMES = { up: "在线", down: "不可达", timeout: "采集超时", noaccess: "无法采集", skipped: "未采集", warn: "警告", crit: "严重", unknown: "未知" };
const STATUS_COLORS = { up: "#4cc38a", down: "#ef4444", warn: "#f5a623", crit: "#ef4444", unknown: "#64748b", timeout: "#f5a623", noaccess: "#f5a623", skipped: "#64748b" };
const fmt1 = v => (typeof v === "number" ? v.toFixed(1).replace(/\.0$/, "") : "—");
const fmt0 = v => (typeof v === "number" ? Math.round(v) : "—");
const pct = v => Math.max(0, Math.min(100, v || 0)) + "%";
const lvl = v => (v >= 90 ? "crit" : v >= 80 ? "warn" : "ok");
const fmtK = v => (v == null ? "—" : v >= 1000 ? (v / 1000).toFixed(1) + "M" : fmt0(v) + "K");
const fmtTs = t => new Date(t * 1000).toLocaleTimeString("zh-CN");
const fmtBackupTs = t => new Date(t * 1000).toLocaleString("zh-CN");
const fmtAge = s => (s == null || s > 1e8 ? "—" : s < 90 ? Math.round(s) + "s 前" : Math.round(s / 60) + "m 前");
const fmtDur = s => { if (!s || s < 0) return "—"; const d = Math.floor(s / 86400); return d > 0 ? d + "天" : Math.floor(s / 3600) + "时"; };
const metricName = m => METRIC_NAMES[m] || m;
const zoneName = z => ZONE_NAMES[z] || z;
const statusName = s => STATUS_NAMES[s] || s;
const SERVICE_CHECK_RESULTS = {
  PASS: "通过", RETIRED: "已退役", TIMEOUT: "超时", UNAVAILABLE: "不可用", QUERY_FAILED: "查询失败",
  PROBE_UNAVAILABLE: "探测不可用", DNS_ERROR: "DNS 错误", NOT_AUTHORITATIVE: "非权威响应",
  UNEXPECTED_ANSWER: "应答不符", TRUST_UNAVAILABLE: "信任证书不可用", CERTIFICATE_INVALID: "证书校验失败",
  CERTIFICATE_EXPIRING: "即将到期", LISTENER_REVIEW: "登记偏差",
  REQUEST_FAILED: "请求失败", INVALID_RESPONSE: "响应无效", UNEXPECTED_SOURCE: "来源不符", STALE: "源数据过期",
};
const SERVICE_CHECK_NAMES = new Map([
  ["address", "地址解析"], ["tls_expiry", "证书有效期"], ["https", "HTTPS 检查"],
  ["liveness", "网关进程"], ["readiness", "上游就绪"], ["listener_registration", "监听登记"],
]);
const serviceCheckName = name => SERVICE_CHECK_NAMES.get(name) ?? name.toUpperCase();
const serviceCheckResult = result => Object.hasOwn(SERVICE_CHECK_RESULTS, result) ? SERVICE_CHECK_RESULTS[result] : "未通过";
const ROLE_HEALTH_STATES = { FRESH: "新鲜", STALE: "已过期", CLOCK_SKEW: "时钟偏差", UNAVAILABLE: "不可用" };
const ROLE_PATHS = { lan: "LAN", tailnet: "Tailnet" };

const UNIT_SERVICE_NAMES = {
  "exec-host-01": "UM870 · PVE", "vm-code-01": "VM101 · 代码 Worker",
  "vm-browser-01": "VM102 · 浏览器 Worker",
};
const UNIT_SERVICE_STATES = {
  UP: "正常", HTTP_ERROR: "HTTP 异常", UNREACHABLE: "无法连接", UNKNOWN: "未知",
};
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
  "nginx.service": "Nginx",
  "work-agent-dns-pilot.service": "DNS",
  "tailscaled.service": "Tailscale",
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
  if (attempt.result === "FAILED") return "失败 · " + roleStateText(attempt.state, attempt.age_seconds);
  if (attempt.result === "PASS") return "成功 · " + roleStateText(attempt.state, attempt.age_seconds);
  return roleStateText(attempt.state, attempt.age_seconds);
};
const observationText = h => {
  const source = h.observation_source || {};
  const when = h.observation_age_s == null ? "未知" : fmtAge(h.observation_age_s);
  return `样本 ${when} · 来源 ${source.collector || "?"}/${source.transport || "unknown"} · 结果 ${h.observation_result || "unknown"}${h.carried_forward ? " · 沿用" : ""}`;
};
const zoneColor = z => ZONE_COLORS[z] || "#94a3b8";
const hostLabel = h => h.display_name || h.access_name || h.id;
// ECharts HTML tooltip 不经过 Vue 的文本转义；所有元数据统一转义后插入。
const escapeHtml = value => String(value ?? "").replace(/[&<>"']/g, ch => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
})[ch]);

createApp({
  setup() {
    const tab = ref("overview");
    const wsOk = ref(false);
    const stale = ref(false);
    const age = ref(null);
    const serviceHealth = ref(null);
    const unitServiceHealth = computed(() => serviceHealth.value?.unit_service_health);
    const configBackup = computed(() => serviceHealth.value?.config_backup);
    const listenerInventory = computed(() => serviceHealth.value?.listener_inventory);
    const listenerNodes = computed(() => {
      if (listenerInventory.value?.state !== "FRESH") return [];
      return Object.entries(CONFIG_BACKUP_HOSTS)
        .filter(([id]) => listenerInventory.value.nodes?.[id])
        .map(([id, name]) => ({ id, name, ...listenerInventory.value.nodes[id] }));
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
    const hosts = ref([]);
    const nodeTypeLabels = ref({});
    const customAlerts = ref([]);
    const fleetAlerts = ref({});
    const detail = ref(null);
    const filter = reactive({ tier: "", zone: "", status: "", nodeType: "all", q: "" });
    const exec = reactive({ host: "", command: "", token: "", result: null, busy: false });
    const execPreview = ref(null);
    const thEdit = ref([]);
    const thBusy = ref(false);
    const thMsg = ref("");
    const thMetrics = Object.keys(METRIC_NAMES);
    const charts = {};
    const chartEls = reactive({});
    let topoChart = null, ws = null, wsTimer = null, topoTimer = null, previewTimer = null;

    // ── 数据计算 ──
    const tiers = computed(() => [...new Set(hosts.value.map(h => h.tier).filter(Boolean))].sort());
    const zones = computed(() => [...new Set(hosts.value.map(h => h.zone).filter(Boolean))]);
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
    const topoZones = ref([]);
    const countBy = s => hosts.value.filter(h => h.status === s).length;
    // firing 告警列表(供管理页静音/已处理; key=host/check 与 alerts.json 同构)
    const firingAlerts = computed(() => Object.entries(fleetAlerts.value)
      .filter(([k, v]) => v.status === "firing" && (v.severity === "warn" || v.severity === "crit"))
      .map(([key, v]) => ({ key, count: v.count || 1, msg: (v.msg || "").slice(0, 80),
                            host: (v.host || key.split("/")[0]), check: (v.check || key.split("/")[1] || "") }))
      .sort((a, b) => b.count - a.count));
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

    const alertHosts = computed(() => [...new Set([
      ...customAlerts.value.map(a => a.host),
      ...hosts.value.filter(h => h.status === "warn" || h.status === "crit").map(h => h.id),
    ])]);
    const filteredHosts = computed(() => hosts.value.filter(h =>
      (!filter.tier || h.tier === filter.tier) &&
      (!filter.zone || h.zone === filter.zone) &&
      (!filter.status || h.status === filter.status) &&
      (filter.nodeType === "all" || (filter.nodeType === "unclassified"
        ? hostNodeTypes(h).length === 0
        : hostNodeTypes(h).includes(filter.nodeType))) &&
      (!filter.q || [h.id, h.access_name, h.display_name].some(name =>
        String(name || "").toLowerCase().includes(filter.q.toLowerCase())))
    ));
    const detailBreaches = computed(() => {
      const b = detail.value?.breaches || {};
      return Object.entries(b).filter(([, v]) => v).map(([k, v]) => ({ k, v }));
    });

    // ── WebSocket(自动重连) ──
    function connectWS() {
      const proto = location.protocol === "https:" ? "wss" : "ws";
      ws = new WebSocket(`${proto}://${location.host}/ws`);
      ws.onopen = () => { wsOk.value = true; };
      ws.onclose = () => { wsOk.value = false; clearTimeout(wsTimer); wsTimer = setTimeout(connectWS, 2000); };
      ws.onerror = () => ws.close();
      ws.onmessage = ev => {
        const msg = JSON.parse(ev.data);
        if (msg.type === "snapshot") {
          nodeTypeLabels.value = msg.node_type_labels || {};
          hosts.value = Object.entries(msg.hosts || {}).map(([id, h]) => ({ id, ...h }));
          age.value = msg.age_s; stale.value = msg.stale;
          customAlerts.value = msg.custom_alerts || []; fleetAlerts.value = msg.fleet_alerts || {};
          if (detail.value && msg.hosts[detail.value.id]) detail.value = { id: detail.value.id, ...msg.hosts[detail.value.id] };
          if (tab.value === "topology") renderTopoSoon();
        } else if (msg.type === "alerts") {
          customAlerts.value = msg.custom_alerts || [];
        } else if (msg.type === "topology") {
          renderTopo(msg);
        }
      };
    }

    // ── 单机详情 + 历史图表 ──
    async function openHost(h) {
      detail.value = h;
      await nextTick();
      drawDetailCharts(h.id);
    }
    function closeHost() {
      detail.value = null;
      Object.values(charts).forEach(c => c && c.dispose());
      Object.keys(charts).forEach(k => delete charts[k]);
    }
    async function drawDetailCharts(host) {
      let hist;
      try {
        const r = await fetch(`/api/history?host=${encodeURIComponent(host)}&hours=24`);
        hist = await r.json();
      } catch { return; }
      if (detail.value?.id !== host) return;  // 模态已切换
      const x = (hist.ts || []).map(fmtTs);
      const mk = (el, series, colors, area) => {
        if (!el) return null;
        const c = echarts.init(el);
        c.setOption({
          grid: { left: 42, right: 10, top: 10, bottom: 22 },
          tooltip: { trigger: "axis", textStyle: { fontSize: 11 } },
          xAxis: { type: "category", data: x, axisLabel: { fontSize: 9, color: "#64748b" } },
          yAxis: { type: "value", axisLabel: { fontSize: 9, color: "#64748b" }, splitLine: { lineStyle: { color: "#1e293b" } } },
          series: series.map((s, i) => ({
            type: "line", data: s.data, name: s.name, showSymbol: false, smooth: true,
            lineStyle: { width: 1.6, color: colors[i] }, itemStyle: { color: colors[i] },
            areaStyle: area ? { opacity: 0.12 } : undefined,
          })),
        });
        return c;
      };
      charts.cpu = mk(chartEls.cpu, [{ name: "CPU%", data: hist.cpu_used_pct }], ["#38bdf8"], true);
      charts.mem = mk(chartEls.mem, [{ name: "内存%", data: hist.mem_used_pct }], ["#a78bfa"], true);
      charts.load = mk(chartEls.load, [{ name: "负载/核", data: hist.load_per_core }], ["#f5a623"], true);
      charts.net = mk(chartEls.net, [
        { name: "↓", data: hist.net_rx_kbps }, { name: "↑", data: hist.net_tx_kbps },
      ], ["#4cc38a", "#f472b6"], false);
    }

    // ── 拓扑 ──
    let topoPending = null;
    function renderTopoSoon() { clearTimeout(topoPending); topoPending = setTimeout(loadTopo, 400); }
    async function loadTopo() {
      try {
        const r = await fetch("/api/topology");
        renderTopo(await r.json());
      } catch { /* 下个 tick 重试 */ }
    }
    function renderTopo(t) {
      const el = document.getElementById("topoChart");
      if (!el || !t.nodes) return;
      if (!topoChart) topoChart = echarts.init(el);
      topoZones.value = [...new Set(t.nodes.map(n => n.zone))];
      const tierSize = { T0: 46, T1: 34, T2: 24, "?": 18 };
      topoChart.setOption({
        tooltip: {
          formatter: p => {
            if (p.dataType !== "node") return "";
            const n = p.data.meta;
            return `<b>${escapeHtml(n.name)}</b><br>${escapeHtml(n.access_name || n.id)} · ID ${escapeHtml(n.id)}` +
              `<br>${escapeHtml(n.zone)} · ${escapeHtml(n.tier)} · ${escapeHtml(n.role)}` +
              `<br>状态: ${escapeHtml(statusName(n.status))}${n.on_tailnet ? " · tailnet" : ""}` +
              `<br>${escapeHtml(observationText(n))}<br>尝试: ${fmtAge(n.attempt_age_s)}` +
              `<br>流量: ↓${fmtK(n.peer_rx / 1024)} ↑${fmtK(n.peer_tx / 1024)} KB`;
          },
        },
        series: [{
          type: "graph", layout: "force", roam: true, draggable: true,
          force: { repulsion: 260, edgeLength: [60, 140], gravity: 0.08 },
          categories: topoZones.value.map(z => ({ name: z, itemStyle: { color: zoneColor(z) } })),
          label: { show: true, fontSize: 10, color: "#cbd5e1", position: "bottom" },
          edgeLabel: { show: false },
          links: t.links.map(l => ({
            source: l.source, target: l.target,
            lineStyle: l.relay === "direct" ? { color: "#334155", width: 1.2, type: "solid" }
                                            : { color: "#475569", width: 1, type: "dashed", curveness: 0.15 },
          })),
          data: t.nodes.map(n => ({
            id: n.id, name: n.name, category: topoZones.value.indexOf(n.zone),
            symbolSize: tierSize[n.tier] || 20,
            itemStyle: {
              color: n.zone === "unmanaged" ? "#334155" : zoneColor(n.zone),
              borderColor: STATUS_COLORS[n.status] || "#64748b",
              borderWidth: n.id === t.hub ? 4 : 2.5,
              borderType: n.on_tailnet ? "solid" : "dashed",
            },
            meta: n,
          })),
        }],
      }, true);
    }

    // ── 远程命令执行 ──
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
        } catch { execPreview.value = null; }
      }, 250);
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

    // ── 阈值配置 ──
    async function saveThresholds() {
      thBusy.value = true; thMsg.value = "";
      try {
        const r = await fetch("/api/alerts-config", {
          method: "PUT", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ thresholds: thEdit.value }),
        });
        const j = await r.json();
        thMsg.value = r.ok ? "✓ 已保存并生效" : `✗ ${j.error}`;
        if (r.ok) thEdit.value = j.thresholds;
      } catch (e) { thMsg.value = "✗ " + e; } finally { thBusy.value = false; }
    }

    // ── 总览服务健康 ──
    let serviceHealthTimer = null;
    let serviceHealthRequest = null;
    let roleHealthSeen = false;
    let unitServiceHealthSeen = false;
    let shadowCoverageSeen = false;
    let configBackupSeen = false;
    let listenerInventorySeen = false;
    let serviceIncidentsSeen = false;
    function unavailableServiceHealth() {
      const unavailable = { state: "UNAVAILABLE" };
      if (roleHealthSeen) unavailable.role_health = { state: "UNAVAILABLE" };
      if (unitServiceHealthSeen) unavailable.unit_service_health = { state: "UNAVAILABLE" };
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
        if (snapshot?.shadow_coverage) shadowCoverageSeen = true;
        if (snapshot?.config_backup) configBackupSeen = true;
        if (snapshot?.listener_inventory) listenerInventorySeen = true;
        if (snapshot?.service_incidents) serviceIncidentsSeen = true;
        serviceHealth.value = ["FRESH", "STALE", "DISABLED"].includes(snapshot?.state)
          || (snapshot?.state === "UNAVAILABLE"
            && (snapshot.role_health || snapshot.service_incidents || snapshot.unit_service_health
              || snapshot.shadow_coverage || snapshot.config_backup || snapshot.listener_inventory))
          ? snapshot : unavailableServiceHealth();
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

    // ── 生命周期 ──
    onMounted(async () => {
      syncServiceHealthPolling();
      connectWS();
      try {
        const r = await fetch("/api/alerts-config");
        thEdit.value = (await r.json()).thresholds || [];
      } catch { /* WS 快照会带 */ }
      loadTopo(); // 首次加载拓扑数据，确保首次点击拓扑标签时有数据
      topoTimer = setInterval(() => { if (tab.value === "topology") loadTopo(); }, 60000);
      window.addEventListener("resize", () => { topoChart && topoChart.resize(); Object.values(charts).forEach(c => c && c.resize()); });
    });
    onBeforeUnmount(() => {
      clearInterval(serviceHealthTimer);
      const pendingServiceHealth = serviceHealthRequest;
      serviceHealthRequest = null;
      pendingServiceHealth?.abort();
      clearInterval(topoTimer); clearTimeout(wsTimer); clearTimeout(previewTimer);
      ws && ws.close(); topoChart && topoChart.dispose();
    });

    return {
      tab, wsOk, stale, age, hosts, customAlerts, fleetAlerts, detail, filter, exec, execPreview,
      serviceHealth, serviceCheckName, serviceCheckResult,
      configBackup, fmtBackupTs, CONFIG_BACKUP_HOSTS, CONFIG_BACKUP_ATTEMPTS, CONFIG_BACKUP_ARCHIVES,
      listenerInventory, listenerNodes, LISTENER_INVENTORY_STATES,
      unitServiceHealth, UNIT_SERVICE_NAMES, UNIT_SERVICE_STATES,
      shadowCoverage, currentShadowCoverage, shadowHosts, SHADOW_STATES,
      SHADOW_SAMPLE_STATES, SHADOW_PAIR_STATES, SHADOW_ROUTES,
      serviceIncidents, latestServiceIncident, incidentSourceText, incidentLedgerText, incidentEndpointText, incidentEventTime,
      roleHealth, opsRole, networkRole, roleStateText, roleAttemptText, ROLE_PATHS, ROLE_UNIT_NAMES, ROLE_UNIT_STATES,
      firingAlerts, actAlert, alertOpMsg,
      thEdit, thBusy, thMsg, thMetrics, chartEls, tiers, zones, topoZones,
      nodeTypeLabels, nodeTypeOptions, hostNodeTypes,
      countBy, alertHosts, filteredHosts, detailBreaches, hostLabel,
      openHost, closeHost, previewExec, runExec, saveThresholds,
      fmt1, fmt0, pct, lvl, fmtK, fmtTs, fmtAge, fmtDur, metricName, zoneName, statusName, zoneColor, observationText,
    };
  },
}).mount("#app");
