"use strict";

(function () {
  let latestHosts = [];
  const SHADOW_REASON_CODES = new Set([
    "central_host_unavailable", "central_invalid_file", "central_invalid_json", "central_missing",
    "central_time_mismatch", "central_unreadable", "clock_error", "clock_unverified", "cycle_mismatch",
    "incomplete_cycle", "invalid_a_envelope", "invalid_a_host", "invalid_a_identity", "invalid_b_envelope",
    "invalid_central_envelope", "invalid_central_source", "invalid_comparison", "invalid_exporter",
    "invalid_file", "invalid_json", "invalid_metrics", "invalid_pve_envelope", "invalid_pve_exporter",
    "invalid_route", "invalid_vm_envelope", "invalid_vm_exporter", "invalid_site", "invalid_site_source",
    "invalid_source", "invalid_timestamp", "missing", "pair_mismatch", "pair_unavailable",
    "pve_observation_unavailable", "route_failed", "sample_attempt_mismatch", "sample_gap",
    "sample_payload_changed", "sample_time_regressed", "site_cycle_unavailable", "site_sample_unavailable",
    "source_unavailable", "stale", "unreadable", "vm_observation_unavailable",
  ]);

  function boundedCount(value, maximum) {
    return Number.isInteger(value) && value >= 0 && value <= maximum ? value : null;
  }

  function knownShadowReason(value) {
    return typeof value === "string" && SHADOW_REASON_CODES.has(value) ? value : null;
  }

  function knownPairReasonEntries(value) {
    if (!value || typeof value !== "object" || Array.isArray(value)) return [];
    return Object.entries(value).flatMap(([reason, count]) => {
      const safeReason = knownShadowReason(reason);
      const safeCount = boundedCount(count, 21_000);
      return safeReason !== null && safeCount !== null ? [[safeReason, safeCount]] : [];
    }).slice(0, 3);
  }

  function esc(val) {
    return String(val == null ? "" : val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function badgeHtml(state, label) {
    const s = state || "UNKNOWN";
    return `<span class="badge" data-state="${esc(s)}">${esc(label || s)}</span>`;
  }

  function fmtAge(ageSeconds) {
    if (ageSeconds == null) return "age=UNKNOWN";
    if (ageSeconds < 120) return `${ageSeconds}s`;
    if (ageSeconds < 7200) return `${Math.round(ageSeconds / 60)}m`;
    if (ageSeconds < 172800) return `${(ageSeconds / 3600).toFixed(1)}h`;
    return `${(ageSeconds / 86400).toFixed(1)}d`;
  }

  function renderViewA(a) {
    const phaseCards = document.getElementById("phase-cards");
    const decisions = a.pending_decisions || {};
    const dagWps = ((a.dag || {}).data || {}).work_packages || [];
    const cap = ((a.agy_capability || {}).data || {}).quota_readback || {};

    phaseCards.innerHTML = [
      {
        label: "当前创世阶段",
        state: "NORMAL",
        val: (a.phase || {}).stage || "P0.4+",
        meta: `模式: ${(a.phase || {}).observatory_mode || "READ_ONLY"}`,
      },
      {
        label: "正式 D0 / T00–T07",
        state: "UNKNOWN",
        val: "未签发 / 全部 UNKNOWN",
        meta: "不提前宣称生产验收通过",
      },
      {
        label: "AGY 周额度余量",
        state: cap.gemini_weekly_used_percent != null ? "NORMAL" : "UNKNOWN",
        val: cap.gemini_weekly_used_percent != null
          ? `已用 ${Number(cap.gemini_weekly_used_percent).toFixed(2)}%`
          : "UNKNOWN",
        meta: `来源: codexbar · 重置: ${cap.gemini_weekly_resets_at || "UNKNOWN"}`,
      },
      {
        label: "创造者待决事项",
        state: (decisions.p0_count || 0) > 0 ? "ANOMALY" : "NORMAL",
        val: `${decisions.decision_count || 0} 项（P0: ${decisions.p0_count || 0}）`,
        meta: `DAG 工作包投影: ${dagWps.length} 项`,
      },
    ].map((c) => `
      <div class="kpi-card">
        <div class="kpi-label"><span>${esc(c.label)}</span>${badgeHtml(c.state)}</div>
        <div class="kpi-value">${esc(c.val)}</div>
        <div class="kpi-meta">${esc(c.meta)}</div>
      </div>
    `).join("");

    const svcGrid = document.getElementById("service-grid");
    svcGrid.innerHTML = (a.services || []).map((env) => {
      const d = env.data || {};
      const deg = d.degradation_summary || null;
      const freshness = String(env.freshness || "").toUpperCase();
      const visibleState = env.state === "NORMAL" && ["STALE", "UNKNOWN", "MISSING"].includes(freshness)
        ? freshness : env.state;
      const sc = deg && deg.shadow_coverage;
      const inc = deg && deg.service_incidents;
      const degReasons = (deg && Array.isArray(deg.degradation_reasons)) ? deg.degradation_reasons : [];
      const detailParts = [];
      if (sc && typeof sc === "object") {
        const scState = ["FRESH", "DEGRADED", "STALE", "UNAVAILABLE", "PASS", "OK", "NORMAL", "HEALTHY"].includes(sc.state) ? sc.state : "UNKNOWN";
        const shadowCounts = sc.counts && typeof sc.counts === "object" && !Array.isArray(sc.counts) ? sc.counts : null;
        const paired = boundedCount(shadowCounts && shadowCounts.paired_hosts, 21_000);
        const sampled = boundedCount(shadowCounts && shadowCounts.sampled_hosts, 21_000);
        const pairTxt = paired !== null && sampled !== null ? ` (${paired}/${sampled} paired)` : "";
        const scReason = knownShadowReason(sc.reason);
        const prEntries = knownPairReasonEntries(shadowCounts && shadowCounts.pair_reasons).map(([k, v]) => `${k}:${v}`).join(", ");
        detailParts.push(`shadow=${scState}${pairTxt}${scReason ? ` [${scReason}]` : ""}${prEntries ? ` {${prEntries}}` : ""}`);
      }
      if (inc && typeof inc === "object") {
        const incidentCounts = inc.counts && typeof inc.counts === "object" && !Array.isArray(inc.counts) ? inc.counts : null;
        const openService = boundedCount(incidentCounts && incidentCounts.open_service, 1_000_000);
        const openSource = boundedCount(incidentCounts && incidentCounts.open_source, 1_000_000);
        if ((openService || 0) > 0 || (openSource || 0) > 0) {
          detailParts.push(`incidents: open_service=${openService}, open_source=${openSource}`);
        }
      }
      if (detailParts.length === 0 && degReasons.length > 0) {
        detailParts.push(degReasons.slice(0, 3).join("; "));
      }
      const detailHtml = detailParts.length > 0
        ? `<div class="small mono mt-4">降级明细: ${esc(detailParts.join(" · "))}</div>`
        : "";
      const srcLine = (env.source_time_utc !== undefined || env.age_seconds !== undefined)
        ? `<div class="small mono muted">来源时间: ${esc(env.source_time_utc || "UNKNOWN")} · age=${esc(fmtAge(env.age_seconds))}</div>`
        : "";
      return `
        <div class="card-item">
          <div class="item-head">
            <strong>${esc(d.name || env.source)}</strong>
            ${badgeHtml(visibleState, `${env.state_label} ${visibleState}`)}
          </div>
          <div class="small muted">${esc(d.role || "")}</div>
          <div class="small mono muted">${esc(env.source)}</div>
          <div class="small mt-6">${esc(env.note)}</div>
          ${detailHtml}
          ${srcLine}
          <div class="small mono muted">观测: ${esc(env.observed_at)} · ${esc(env.freshness)}</div>
        </div>
      `;
    }).join("");

    const cs = a.cockpit_compute_freshness || {};
    document.getElementById("compute-staleness-box").innerHTML = `
      <div class="item-head">
        <strong>Cockpit 算力摘要新鲜度探针（/api/compute/status）</strong>
        ${badgeHtml(cs.state, `${cs.state_label || ""} ${cs.state || "UNKNOWN"}`)}
      </div>
      <div class="small mono muted">
        source_time=${esc(cs.source_time_utc || "UNKNOWN")} · age=${esc(fmtAge(cs.age_seconds))} · ${esc(cs.note || "")}
      </div>
    `;

    const roles = a.architecture_roles || {};
    const rolesBox = document.getElementById("arch-roles-box");
    if (rolesBox) {
      rolesBox.innerHTML = `
        <div class="item-head"><strong>入口职责边界（不建立竞争性观察台）</strong>${badgeHtml("NORMAL", "READ_ONLY_SEPARATED")}</div>
        <div class="small muted mt-4">• <strong>World Observatory</strong>：${esc(roles.world_observatory || "")}</div>
        <div class="small muted">• <strong>HawkUI-Fleet (3000)</strong>：${esc(roles.hawkui_fleet || "")}</div>
        <div class="small muted">• <strong>OMOStation Cockpit (8090)</strong>：${esc(roles.omostation_cockpit || "")}</div>
        <div class="small muted">• <strong>Creator Lab (独立 CLI)</strong>：${esc(roles.creator_lab || "")}</div>
      `;
    }
  }

  function renderHostsTable() {
    const q = (document.getElementById("host-filter").value || "").trim().toLowerCase();
    const st = document.getElementById("host-status-filter").value;
    const tbody = document.getElementById("hosts-tbody");
    const filtered = latestHosts.filter((h) => {
      const statusLow = String(h.status || "").toLowerCase();
      if (st === "up" && !["up", "online", "ok"].includes(statusLow)) return false;
      if (st === "down" && ["up", "online", "ok"].includes(statusLow)) return false;
      if (!q) return true;
      return `${h.name} ${h.id} ${h.site} ${h.role} ${h.status}`.toLowerCase().includes(q);
    });
    if (!filtered.length) {
      tbody.innerHTML = `<tr><td colspan="5" class="muted">无匹配节点（EMPTY）</td></tr>`;
      return;
    }
    tbody.innerHTML = filtered.map((h) => {
      const low = String(h.status || "").toLowerCase();
      const stCode = ["up", "online", "ok"].includes(low) ? "NORMAL"
        : ["down", "offline", "error"].includes(low) ? "ANOMALY" : "UNKNOWN";
      const cpu = h.cpu_pct != null ? `${h.cpu_pct}%` : "—";
      const mem = h.mem_pct != null ? `${h.mem_pct}%` : "—";
      return `
        <tr>
          <td class="mono"><strong>${esc(h.name)}</strong><div class="small muted">${esc(h.id)}</div></td>
          <td>${esc(h.site)}</td>
          <td>${esc(h.role)}</td>
          <td>${badgeHtml(stCode, h.status)}</td>
          <td class="mono">${esc(cpu)} / ${esc(mem)}</td>
        </tr>
      `;
    }).join("");
  }

  function renderViewB(b) {
    const fl = b.fleet_overview || {};
    const fd = fl.data || {};
    latestHosts = fd.hosts || [];
    document.getElementById("fleet-provenance").innerHTML =
      `${badgeHtml(fl.state, fl.freshness)} ${esc(fmtAge(fl.age_seconds))}`;

    document.getElementById("topology-kpis").innerHTML = [
      {
        label: "Fleet 节点总数",
        state: fl.state,
        val: fd.host_count != null ? `${fd.host_count} 台` : "UNKNOWN",
        meta: `在线: ${fd.up_count ?? "?"} · 离线: ${fd.down_count ?? "?"} · 告警: ${fd.fleet_alerts_count ?? "?"}`,
      },
      {
        label: "HawkUI 服务探针",
        state: (b.service_health || {}).state,
        val: (b.service_health || {}).state_label || "UNKNOWN",
        meta: `来源: ${(b.service_health || {}).source || ""}`,
      },
      {
        label: "Mac-04 17:42 只读回执",
        state: (b.mac04_readback || {}).state,
        val: ((b.mac04_readback || {}).data || {}).status || "已采集",
        meta: `来源时间: ${(b.mac04_readback || {}).source_time_utc || "UNKNOWN"}`,
      },
      {
        label: "Studio 72h 模型窗口",
        state: (b.studio_model_window || {}).state,
        val: "UNFINALIZED（保留失败）",
        meta: "严格遵循不重启、不重放纪律",
      },
    ].map((c) => `
      <div class="kpi-card">
        <div class="kpi-label"><span>${esc(c.label)}</span>${badgeHtml(c.state)}</div>
        <div class="kpi-value">${esc(c.val)}</div>
        <div class="kpi-meta">${esc(c.meta)}</div>
      </div>
    `).join("");

    renderHostsTable();

    const mrc = b.mac04_rootcause || {};
    const mrd = b.mac04_readback || {};
    document.getElementById("mac04-panel").innerHTML = `
      <div class="item-head">
        <strong>unit-mac-04 根因独立复核（mini 17:48）</strong>
        ${badgeHtml(mrc.state, mrc.freshness)}
      </div>
      <p class="small">${esc((mrc.data || {}).summary || mrc.note)}</p>
      <div class="small mono muted">来源: ${esc(mrc.source)} · SHA256: ${esc((mrc.sha256 || "").slice(0, 16))}…</div>
      <div class="small mono muted">最新 SSH 回执: ${esc(mrd.source)} (${esc(mrd.state)})</div>
    `;

    const sw = b.studio_model_window || {};
    const swd = sw.data || {};
    document.getElementById("studio-window-panel").innerHTML = `
      <div class="item-head">
        <strong>O3 固定模型观察窗（Qwen3 4B · unit-mac-04）</strong>
        ${badgeHtml(sw.state, sw.freshness)}
      </div>
      <div class="small">封存窗口状态: <span class="mono">${esc(swd.window_status || "UNFINALIZED")}</span> · 健康采样/推理以封存审计与小时运行日志为准，slot 588 capture_rejected 保留未重跑。</div>
      <div class="small mono muted">SHA256: ${esc((sw.sha256 || "").slice(0, 16))}…</div>
    `;
  }

  function renderViewC(c) {
    document.getElementById("agents-grid").innerHTML = (c.agents_roster || []).map((a) => `
      <div class="card-item">
        <div class="item-head">
          <strong class="mono">${esc(a.agent_id)}</strong>
          ${badgeHtml(a.status.startsWith("OBSERVED_IN") ? "NORMAL" : a.status.includes("PAUSED") ? "STALE" : a.status === "UNKNOWN" ? "UNKNOWN" : "ANOMALY", a.status)}
        </div>
        <div class="small">${esc(a.role)}</div>
        <div class="small mono muted mt-4">${esc(a.runtime)}</div>
        <div class="small muted">OMO 准入: ${esc(a.omo_admission)}</div>
        <div class="small muted">职责: ${esc(a.scope)}</div>
        <div class="small mono muted">来源: ${esc(a.source || "UNKNOWN")} · 观测: ${esc(a.observed_at || "UNKNOWN")}</div>
        ${a.worktree ? `<div class="small mono muted">Worktree: ${esc(a.worktree)}</div>` : ""}
      </div>
    `).join("");

    const mb = c.mailbox_reconciliation || {};
    const mbd = mb.data || {};
    document.getElementById("mailbox-provenance").innerHTML =
      `${badgeHtml(mb.state, mb.state_label)} 共 ${mbd.total_messages ?? 0} 条 · 校验通过 ${mbd.valid_messages ?? 0}`;

    const handshakesHtml = (mbd.handshakes || []).map((h) => `
      <div class="small mono">
        • ${esc(h.pair)} | ${esc(h.hello_id)} → ACK(${h.ack_count}): ${esc((h.ack_ids || []).join(", ") || "PENDING")}
        ${badgeHtml(h.verified_unique_ack ? "NORMAL" : "ANOMALY", h.verified_unique_ack ? "VERIFIED" : "OPEN")}
      </div>
    `).join("");

    document.getElementById("mailbox-summary").innerHTML = `
      <div class="callout">
        <div class="small mono">全量语料 SHA-256: ${esc((mbd.corpus_sha256 || "").slice(0, 24))}… · 重复ID: ${Object.keys(mbd.duplicate_ids || {}).length} · 待ACK: ${(mbd.pending_acks || []).length}</div>
        <div class="mt-6">${handshakesHtml || "<span class='muted small'>暂无 HELLO 记录</span>"}</div>
      </div>
    `;

    const tr = c.task_registry || {};
    const trd = tr.data || {};
    const trBox = document.getElementById("task-registry-box");
    if (trBox) {
      const formal = (trd.formal_omo_tasks || []).map((t) => `${t.task_id}(${t.source_status_last_read})`).join(", ") || "NONE";
      const devt = (trd.isolated_dev_track_tasks || []).map((t) => `${t.task_id}`).join(", ") || "NONE";
      trBox.innerHTML = `
        <div class="item-head"><strong>任务权威分离（OMO 正式任务 vs 隔离开发轨）</strong>${badgeHtml(tr.state, tr.freshness)}</div>
        <div class="small mono muted mt-4">正式 OMO 任务 (${(trd.formal_omo_tasks || []).length}): ${esc(formal)}</div>
        <div class="small mono muted">隔离开发轨 (${(trd.isolated_dev_track_tasks || []).length}): ${esc(devt)}</div>
      `;
    }

    document.getElementById("agy-codex-timeline").innerHTML = (mbd.agy_codex_messages || []).map((m) => `
      <div class="timeline-item">
        <div class="item-head">
          <strong class="mono">${esc(m.type)} · ${esc(m.message_id)}</strong>
          <span class="small mono muted">${esc(m.created_at)}</span>
        </div>
        <div class="small mono muted">${esc(m.from)} → ${esc(m.to)} · task=${esc(m.task_id)}${m.reply_to ? ` · reply_to=${esc(m.reply_to)}` : ""}</div>
        <div class="small mt-4">${esc(m.summary)}</div>
      </div>
    `).join("") || `<div class="muted small">暂无 AGY ↔ Codex 消息</div>`;

    const dag = c.dag || {};
    const wps = ((dag.data || {}).work_packages) || [];
    document.getElementById("dag-provenance").innerHTML =
      `${badgeHtml(dag.state, dag.freshness)} updated=${esc(((dag.data || {}).updated_at || "").slice(0, 19))}`;
    document.getElementById("dag-tbody").innerHTML = wps.map((w) => `
      <tr>
        <td class="mono"><strong>${esc(w.id)}</strong></td>
        <td class="mono">${esc(w.track || "—")}</td>
        <td>${badgeHtml("UNKNOWN", w.status || "PROJECTED")}</td>
        <td class="small mono muted">${esc(w.latest_live_evidence || w.summary || "—")}</td>
      </tr>
    `).join("") || `<tr><td colspan="4" class="muted">DAG 缺测</td></tr>`;
  }

  function renderViewD(d) {
    const rt = d.live_runtime_status || {};
    const hist = d.sealed_history || {};
    const hd = hist.data || {};
    const acts = hd.activities || [];
    document.getElementById("life-panel").innerHTML = `
      <div class="item-head">
        <strong>当前实时运行态</strong>
        ${badgeHtml(rt.state, `${rt.state_label} ${rt.state}`)}
      </div>
      <p class="small">${esc(rt.note)}</p>
      <div class="small mono muted mb-12">
        formal_d0_signed=false · engineering_write_authority_granted_to_digital_life=false · 封存来源 SHA-256: ${esc((hist.sha256 || "").slice(0, 16))}…
      </div>
      <div class="card-grid">
        ${acts.map((act) => `
          <div class="card-item">
            <div class="item-head">
              <strong class="mono">${esc(act.id)} · ${esc(act.actor_id)}</strong>
              ${badgeHtml(act.terminal_status === "ok" ? "NORMAL" : "UNKNOWN", act.terminal_status)}
            </div>
            <div class="small">${esc(act.role)} · ${esc(act.action)}</div>
            <div class="small mono muted">任务: ${esc(act.task_id || act.anchor_task_id || "—")}</div>
            <div class="small mono muted">观测: ${esc(act.observed_at_utc)}</div>
          </div>
        `).join("")}
      </div>
    `;
  }

  function renderViewE(e) {
    const li = e.live_interfaces || {};
    const kos = li.kos || {};
    const ag = li.agora_bos_memory || {};
    const ck = li.cockpit_memory_bridge || {};
    const ckData = ck.data || {};
    const ckDataMode = typeof ckData.data_mode === "string" ? ckData.data_mode : "";
    const ckModePresent = ckDataMode !== "";
    const ckFixtureOnly = ckDataMode === "fixture";
    const ckMixedMode = ckDataMode === "mixed";
    const ckNonLiveMode = ckModePresent && ckDataMode !== "live";
    const ckLiveMode = ckDataMode === "live";
    // 缺字段 fail-closed：只有 data_mode === "live" 且 neo4j_available/neo4j_recall 严格 === true
    // 才算证实的健康；缺失/null/undefined/0/"false" 一律不视为可用。
    const ckRecallVerified = ckData.neo4j_available === true && ckData.neo4j_recall === true;
    const ckKnowledgeDegraded = !ckLiveMode || !ckRecallVerified;
    const ckDegradedReason = ckFixtureOnly
      ? "fixture 数据 · 生产召回未就绪"
      : (ckMixedMode
        ? "mixed 数据（部分后端 fixture）· 生产召回未就绪"
        : (ckNonLiveMode
          ? `${ckDataMode} 数据 · 生产召回未就绪`
          : (!ckModePresent
            ? "数据模式未证实（data_mode 缺失或非字符串）· 生产知识召回不可用"
            : "生产知识召回不可用或未证实（neo4j_available/neo4j_recall 未严格为 true）")));
    const app = e.applied_experience_demo || {};

    document.getElementById("knowledge-interfaces").innerHTML = [
      {
        label: "KOS 本地知识索引 (8766)",
        state: kos.state,
        val: kos.data ? `${kos.data.documents} 文档` : "不可达",
        meta: kos.data ? `实体 ${kos.data.entities} · 关系 ${kos.data.relations}` : kos.note,
      },
      {
        label: "Agora BOS 记忆路由 (7431)",
        state: ag.state,
        val: ag.data ? `${ag.data.bos_func_resolvable}/${ag.data.bos_internal_total} 可解析` : "不可达",
        meta: ag.note || "",
      },
      {
        label: "Cockpit Memory Bridge (8090)",
        state: ckKnowledgeDegraded ? "ANOMALY" : ck.state,
        val: ckNonLiveMode
          ? "仅演示数据"
          : (!ckModePresent
            ? "数据模式未证实"
            : (ckLiveMode && !ckRecallVerified
              ? "生产召回未就绪"
              : (ck.state === "NORMAL" ? "健康" : (ck.state_label || "异常")))),
        meta: ckKnowledgeDegraded
          ? `接口状态 ${ck.state_label || ck.state || "UNKNOWN"} · ${ckDegradedReason}`
          : (ck.note || ""),
      },
      {
        label: "AGY-03 经验实证门 (preflight)",
        state: app.passed ? "NORMAL" : "ANOMALY",
        val: app.passed ? `PASS (${app.python_version})` : "REJECTED",
        meta: `${app.memory_id} · ${app.abi_tag}`,
      },
    ].map((c) => `
      <div class="kpi-card">
        <div class="kpi-label"><span>${esc(c.label)}</span>${badgeHtml(c.state)}</div>
        <div class="kpi-value">${esc(c.val)}</div>
        <div class="kpi-meta">${esc(c.meta)}</div>
      </div>
    `).join("");

    document.getElementById("knowledge-assets-list").innerHTML = (e.knowledge_assets || []).map((ka) => `
      <div class="asset-card">
        <div class="item-head">
          <strong>${esc(ka.title)}</strong>
          ${badgeHtml(ka.lifecycle_state === "WITHDRAWN" ? "ANOMALY" : "NORMAL", ka.lifecycle_state)}
        </div>
        <div class="small mono muted">${esc(ka.memory_id)} · 域: ${esc(ka.domain)} · 访问: ${esc(ka.access_policy)}</div>
        <div class="small mt-4">${esc(ka.conflict_or_revocation)}</div>
        <details>
          <summary>查看修订历史与证据链 (${(ka.version_history || []).length} 条)</summary>
          <ul>
            ${(ka.version_history || []).map((v) => `<li class="small mono">${esc(JSON.stringify(v))}</li>`).join("")}
          </ul>
          <div class="small mono muted">证据: ${esc((ka.evidence_refs || []).join(", "))}</div>
        </details>
      </div>
    `).join("");

    document.getElementById("research-links-list").innerHTML = (e.research_links || []).map((r) => `
      <div class="asset-card">
        <div class="item-head">
          <strong class="mono">${esc(r.topic_id)} · ${esc(r.title)}</strong>
          ${badgeHtml(r.status.includes("CONFLICT") ? "ANOMALY" : r.status.includes("UNKNOWN") ? "UNKNOWN" : "NORMAL", r.status)}
        </div>
        <div class="small mono muted">关联知识: ${esc((r.linked_knowledge || []).join(", "))}</div>
        <div class="small mono muted">依据: ${esc(r.evidence_ref)}</div>
      </div>
    `).join("");

    document.getElementById("trust-domains-list").innerHTML = (e.trust_domains || []).map((td) => `
      <div class="small mono td-row">
        • <strong>${esc(td.domain)}</strong> → ${esc(td.observatory_exposure)} <span class="muted">(${esc(td.source)})</span>
      </div>
    `).join("");
  }

  function renderViewF(f) {
    const roll = f.resource_rollup_026 || {};
    const rd = roll.data || {};
    const totals = (rd.resources || {}).totals || {};
    const brief = f.creator_decision_brief || {};

    document.getElementById("value-kpis").innerHTML = [
      {
        label: "INF-026 累计真实响应",
        state: roll.state,
        val: totals.responses != null ? `${totals.responses} 条` : "UNKNOWN",
        meta: `输入 ${totals.input_tokens ?? "?"} / 输出 ${totals.output_tokens ?? "?"} tokens`,
      },
      {
        label: "能耗 / 创造者人时 / 净效率",
        state: "UNKNOWN",
        val: "UNKNOWN",
        meta: "按宪章 G15 保持诚实缺测，不虚构收益",
      },
      {
        label: "WP11 / C-1 MBP 备份决定",
        state: "ANOMALY",
        val: "保留旧盘 (12-19 复核)",
        meta: "替代备份与抽样恢复仍未取证，T05 未关闭",
      },
      {
        label: "AGY-04 决策简报工具",
        state: "NORMAL",
        val: "IMPLEMENTED / VERIFIED",
        meta: `采用状态: ${brief.adoption_status || "PENDING_CREATOR_ADOPTION"}`,
      },
    ].map((c) => `
      <div class="kpi-card">
        <div class="kpi-label"><span>${esc(c.label)}</span>${badgeHtml(c.state)}</div>
        <div class="kpi-value">${esc(c.val)}</div>
        <div class="kpi-meta">${esc(c.meta)}</div>
      </div>
    `).join("");

    document.getElementById("decisions-list").innerHTML = (brief.decisions || []).map((d) => `
      <div class="decision-card">
        <div class="item-head">
          <strong>[${esc(d.urgency)}] ${esc(d.title)}</strong>
          ${badgeHtml(d.urgency === "P0" ? "ANOMALY" : "UNKNOWN", d.current_status)}
        </div>
        <div class="small muted">责任主体: ${esc(d.owner)} · 截止: ${esc(d.deadline_condition || "—")}</div>
        <div class="small mt-4"><strong>问题：</strong>${esc(d.problem || "")}</div>
        <div class="small mt-4"><strong>建议：</strong>${esc(d.recommendation || d.evidence_summary)}</div>
        <div class="small muted mt-4">风险: ${esc(d.risk || "—")} ｜ 预算: ${esc(d.budget || "—")}</div>
        <div class="small muted">默认处置: ${esc(d.default_if_deferred)}</div>
        <details>
          <summary>查看可选方案、回退路径与证据引用</summary>
          <ol>${(d.options || []).map((o) => `<li class="small">${esc(o)}</li>`).join("")}</ol>
          <div class="small muted">回退: ${esc(d.rollback || "—")}</div>
          <div class="small mono muted">${esc((d.evidence_refs || []).join(", "))}</div>
        </details>
      </div>
    `).join("");

    document.getElementById("rollup-provenance").innerHTML =
      `${badgeHtml(roll.state, roll.freshness)} SHA256: ${esc((roll.sha256 || "").slice(0, 12))}…`;
    const batches = (rd.resources || {}).batches || [];
    document.getElementById("rollup-tbody").innerHTML = batches.map((b) => `
      <tr>
        <td class="mono">${esc(b.id)}</td>
        <td class="mono">${esc(b.responses)}</td>
        <td class="mono">${esc(b.input_tokens)} / ${esc(b.output_tokens)}</td>
        <td>${badgeHtml(b.status === "PASS" ? "NORMAL" : b.status === "FAIL" ? "ANOMALY" : "UNKNOWN", b.status)}</td>
      </tr>
    `).join("") || `<tr><td colspan="4" class="muted">无批次数据</td></tr>`;
  }

  async function runKosSearch(query) {
    const metaEl = document.getElementById("kos-search-meta");
    const resEl = document.getElementById("kos-search-results");
    metaEl.textContent = "正在检索本地 KOS…";
    try {
      const resp = await fetch(`/api/observatory/knowledge/search?q=${encodeURIComponent(query)}&limit=6`);
      const env = await resp.json();
      const hits = ((env.data || {}).results) || [];
      metaEl.innerHTML = `${badgeHtml(env.state, env.state_label)} 查询="${esc(query)}" · 返回 ${hits.length} 条 · ${esc(env.note || "")}`;
      if (!hits.length) {
        resEl.innerHTML = `<div class="muted small">无命中记录（${esc(env.state)}）</div>`;
        return;
      }
      resEl.innerHTML = hits.map((h) => `
        <div class="search-hit">
          <div class="item-head">
            <strong>${esc(h.title || h.doc_id)}</strong>
            <span class="badge" data-state="NORMAL">${esc(h.kind)} · ${esc(h.zone)}</span>
          </div>
          <div class="small mono muted">${esc(h.canonical_path || "")}</div>
          <div class="small mt-4">${esc(h.snippet || "")}</div>
        </div>
      `).join("");
    } catch (err) {
      metaEl.innerHTML = `${badgeHtml("ERROR", "检索失败")} ${esc(err)}`;
    }
  }

  async function loadAll() {
    const metaEl = document.getElementById("global-meta");
    metaEl.textContent = "正在拉取六大视图实时与封存证据…";
    try {
      const resp = await fetch("/api/observatory/full");
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const full = await resp.json();
      const v = full.views || {};
      renderViewA(v.A_overview || {});
      renderViewB(v.B_topology || {});
      renderViewC(v.C_command || {});
      renderViewD(v.D_life || {});
      renderViewE(v.E_knowledge || {});
      renderViewF(v.F_value || {});
      metaEl.textContent = `观测时刻: ${full.observed_at} · 快照 SHA-256: ${(full.snapshot_sha256 || "").slice(0, 16)}…`;
    } catch (err) {
      metaEl.textContent = `读取失败: ${err}`;
    }
  }

  function setupEvents() {
    document.getElementById("refresh-btn").addEventListener("click", loadAll);
    document.getElementById("host-filter").addEventListener("input", renderHostsTable);
    document.getElementById("host-status-filter").addEventListener("change", renderHostsTable);
    document.getElementById("kos-search-form").addEventListener("submit", (ev) => {
      ev.preventDefault();
      runKosSearch(document.getElementById("kos-query-input").value);
    });
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        const target = btn.dataset.view;
        document.querySelectorAll(".view-section").forEach((sec) => {
          sec.classList.toggle("hidden", target !== "all" && sec.id !== target);
        });
      });
    });
  }

  if (typeof globalThis !== "undefined") {
    globalThis.__WORLD_OBSERVATORY_RENDER__ = {
      esc,
      badgeHtml,
      renderViewA,
      renderViewB,
      renderViewC,
      renderViewD,
      renderViewE,
      renderViewF,
    };
  }

  document.addEventListener("DOMContentLoaded", () => {
    setupEvents();
    loadAll();
    runKosSearch("genesis");
  });
})();
