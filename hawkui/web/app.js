/* HawkUI-Fleet 前端 — Vue3 global build + ECharts,零构建。 */
"use strict";

const { createApp, reactive, ref, computed, nextTick, onMounted, onBeforeUnmount } = Vue;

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
const fmtAge = s => (s == null || s > 1e8 ? "—" : s < 90 ? Math.round(s) + "s 前" : Math.round(s / 60) + "m 前");
const fmtDur = s => { if (!s || s < 0) return "—"; const d = Math.floor(s / 86400); return d > 0 ? d + "天" : Math.floor(s / 3600) + "时"; };
const metricName = m => METRIC_NAMES[m] || m;
const zoneName = z => ZONE_NAMES[z] || z;
const statusName = s => STATUS_NAMES[s] || s;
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
    const hosts = ref([]);
    const customAlerts = ref([]);
    const fleetAlerts = ref({});
    const detail = ref(null);
    const filter = reactive({ tier: "", zone: "", status: "", q: "" });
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

    // ── 生命周期 ──
    onMounted(async () => {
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
      clearInterval(topoTimer); clearTimeout(wsTimer); clearTimeout(previewTimer);
      ws && ws.close(); topoChart && topoChart.dispose();
    });

    return {
      tab, wsOk, stale, age, hosts, customAlerts, fleetAlerts, detail, filter, exec, execPreview,
      firingAlerts, actAlert, alertOpMsg,
      thEdit, thBusy, thMsg, thMetrics, chartEls, tiers, zones, topoZones,
      countBy, alertHosts, filteredHosts, detailBreaches, hostLabel,
      openHost, closeHost, previewExec, runExec, saveThresholds,
      fmt1, fmt0, pct, lvl, fmtK, fmtTs, fmtAge, fmtDur, metricName, zoneName, statusName, zoneColor, observationText,
    };
  },
}).mount("#app");
