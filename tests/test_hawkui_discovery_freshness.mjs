import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { createContext, runInContext } from 'node:vm';

const read = path => readFileSync(new URL(`../hawkui/web/${path}`, import.meta.url), 'utf8');
const base = Date.UTC(2026, 11, 5, 3);
const minute = 60_000;
const iso = milliseconds => new Date(milliseconds).toISOString();
const counts = { present: 28, inventory_clue: 27, server_candidate: 0, mobile_endpoint: 1, identity_conflict: 0 };

function sample(overrides = {}) {
  return {
    source: 'infra-ops-01',
    scope: 'tailnet_device_discovery',
    status: 'ok',
    last_success_at: iso(base),
    fresh_until: iso(base + 30 * minute),
    counts,
    observation_age_s: 0,
    snapshot_age_s: 0,
    enrollment_receipts: {
      status: 'ok',
      checked_at: iso(base),
      received_total: 1,
      latest_received_at: iso(base - minute),
    },
    ...overrides,
  };
}

function mountDiscovery() {
  let now = base;
  const timers = new Map();
  const intervals = new Map();
  let setup;
  const context = createContext({
    location: { protocol: "http:", host: "127.0.0.1", pathname: "/", search: "" },
    history: { replaceState() {} },
    document: { createElement: () => makeDecoderElement() },
    window: { addEventListener() {}, removeEventListener() {} },
    AbortController: class { abort() {} },
    WebSocket: class {
      constructor() {
        context.__latestWebSocket = this;
        context.__wsInstances.push(this);
        queueMicrotask(() => this.onopen?.());
      }
      emit(message) { this.onmessage({data: JSON.stringify(message)}); }
      close() { this.onclose?.(); }
    },
    Date: class extends Date { static now() { return now; } },
    __runMounted: [],
    __wsInstances: [],
    __mountedSetup: null,
    setTimeout(callback, delay) {
      const token = Symbol();
      timers.set(token, { callback, due: now + delay });
      return token;
    },
    clearTimeout(token) { timers.delete(token); },
    setInterval(callback, delay) {
      const token = Symbol();
      intervals.set(token, { callback, delay });
      return token;
    },
    clearInterval(token) { intervals.delete(token); },
  });
  const vue = runInContext(`${read('vendor/vue.global.prod.js')}\nVue`, context);
  const scope = vue.effectScope();
  context.process = { env: { NODE_ENV: "test" } };
  context.Vue = {
    ...vue,
    effectScope: () => { const activeScope = vue.effectScope(); return new Proxy(activeScope, { get(target, prop) { if (prop === "run") return callback => target.run(() => { const result = callback(); context.__mountedSetup = result; return result; }); return target[prop]; } }); },
    createApp: component => ({ mount: () => { context.__mountedSetup = scope.run(component.setup); context.__runMounted.forEach(callback => callback()); } }),
    onMounted(callback) { context.__runMounted.push(callback); },
    onBeforeUnmount() {},
  };
  runInContext(read('app.js'), context);
  return {
    get view() { return context.__mountedSetup.deviceDiscovery.value; },
    get liveUpRatio() { return context.__mountedSetup.reachableRatio.value; },
    get liveUpCount() { return context.__mountedSetup.liveUpCount.value; },
    get liveReachableCount() { return context.__mountedSetup.liveReachableCount.value; },
    get liveHostCount() { return context.__mountedSetup.liveHostCount.value; },
    get liveSampledCount() { return context.__mountedSetup.liveSampledHosts.value.length; },
    metricSummaryText() {
      const view = context.__mountedSetup;
      const template = read('index.html').match(/<div class="sum-sub">\{\{ attentionUnknown \? '健康数未知'[^\n]*<\/div>/)?.[0];
      assert.ok(template, '指标摘要模板必须存在');
      const render = vue.compile(template);
      return render.call(null, {attentionUnknown: view.attentionUnknown.value,
        liveUpCount: view.liveUpCount.value, liveHostCount: view.liveHostCount.value,
        liveMetricBreachCount: view.liveMetricBreachCount?.value,
        liveMetricUnknownCount: view.liveMetricUnknownCount?.value}, {}).children;
    },
    relaySummaryText() {
      const view = context.__mountedSetup;
      const template = read('index.html').match(/<div class="sum-sub" v-if="!attentionUnknown && liveRelayOnlyCount > 0">[^\n]*<\/div>/)?.[0];
      assert.ok(template);
      const rendered = vue.compile(template).call(null, {attentionUnknown: view.attentionUnknown.value,
        liveRelayOnlyCount: view.liveRelayOnlyCount.value}, {});
      return rendered.type === vue.Comment ? null : rendered.children;
    },
    get currentSummary() {
      const view = context.__mountedSetup;
      return { attention: Array.from(view.attention.value, host => host.id),
        faults: view.faultCount.value, transient: view.transientCount.value,
        thresholds: view.thresholdHitCount.value, down: view.realDownCount.value,
        breakdown: {...view.faultStatusCounts.value} };
    },
    projectAge(host) { return context.__mountedSetup.projectedObservationAge(host); },
    get fleetSnapshotAt() { return context.__mountedSetup.fleetSnapshotAt?.value ?? null; },
    get stale() { return context.__mountedSetup.stale.value; },
    get dataState() { return context.__mountedSetup.dataState.value; },
    get receiptAt() { return context.__mountedSetup.hosts.value[0]?.snapshot_received_at; },
    get carriedForward() { return context.__mountedSetup.hosts.value.find(host => host.id === "infra-ops-02")?.carried_forward; },
    get pulseTones() { return Array.from(context.__mountedSetup.pulseHosts.value, p => p.tone); },
    get pulseTitles() { return Array.from(context.__mountedSetup.pulseHosts.value, p => p.title); },
    get alertCount() { return context.__mountedSetup.customAlerts.value.length; },
    isFresh(snapshotAt, snapshotAge, samples, now, ttl) { return context.__mountedSetup.isFleetSnapshotFresh(snapshotAt, snapshotAge, samples, now, ttl); },
    get freshnessTick() { return [...intervals.values()].find(({ delay }) => delay === 1000); },
    setFleet(value) {
      const snapshotAge = (now - value.ts * 1000) / 1000;
      const hosts = Object.fromEntries(Object.entries(context.__mountedSetup.hosts.value).map(([id, host]) => [id, {...host, snapshot_age_s: snapshotAge, snapshot_received_at: now}]));
      context.__wsInstances.at(-1).emit({type: "snapshot", hosts, ts: value.ts, age_s: snapshotAge, stale_after_s: 900});
      return vue.nextTick();
    },
    emit(message) { message.ts = message.ts ?? base / 1000; context.__wsInstances.at(-1).emit(message); return vue.nextTick(); },
    push(value) {
      const host = { ...value, id: 'infra-ops-01', tailnet_device_discovery: value, observation_age_s: 0 };
      const message = { type: "snapshot", hosts: { "infra-ops-01": host }, ts: now / 1000, age_s: 0, stale_after_s: 900, collection_scope: "full", selected_host_ids: ["infra-ops-01"], collector: "test" };
      context.__wsInstances.at(-1).emit(message);
      return vue.nextTick();
    },
    pushPartial() {
      const active = { id: "infra-ops-01", status: "up", observation_age_s: 0 };
      const carried = { id: "infra-ops-02", status: "up", observation_age_s: 30, carried_forward: true };
      context.__wsInstances.at(-1).emit({type: "snapshot", hosts: {"infra-ops-01": active, "infra-ops-02": carried}, ts: now / 1000, age_s: 0, stale_after_s: 900, collection_scope: "partial", selected_host_ids: ["infra-ops-01"]});
      return vue.nextTick();
    },
    pushMalformedState({dataState = "UNKNOWN", ts = now / 1000, stale = false} = {}) {
      const hosts = {
        "infra-ops-01": {id: "infra-ops-01", status: "crit", state: "up", breaches: {cpu_used_pct: "crit"}, observation_age_s: 0},
        "infra-ops-02": {id: "infra-ops-02", status: "down", state: "down", carried_forward: true, observation_age_s: 30},
      };
      context.__wsInstances.at(-1).emit({type: "snapshot", ts, age_s: 0, stale, stale_after_s: 900, collection_scope: "partial", selected_host_ids: ["infra-ops-01"], data_state: dataState, state_error: dataState === "UNKNOWN" ? "invalid_snapshot" : null, hosts, custom_alerts: [{host: "infra-ops-01", metric: "cpu_used_pct", severity: "crit"}], fleet_alerts: {stale: {status: "firing"}}});
      return vue.nextTick();
    },
    mount() { context.__runMounted.forEach(callback => callback()); return vue.nextTick(); },
    async advanceTo(target) {
      for (let iteration = 0; iteration < 20; iteration++) {
        const next = [...timers].sort(([, a], [, b]) => a.due - b.due)[0];
        if (!next || next[1].due > target) {
          now = target;
          for (const timer of intervals.values()) timer.callback();
          await vue.nextTick();
          return;
        }
        const [token, timer] = next;
        timers.delete(token);
        now = timer.due;
        timer.callback();
        await vue.nextTick();
      }
      assert.fail('repeated timers failed to settle');
    },
    stop() { scope.stop(); },
  };
}

test('device counts expire without a new WebSocket sample, after the independent receipt expires', async t => {
  const discovery = mountDiscovery();
  t.after(() => discovery.stop());
  await discovery.push(sample());
  assert.equal(discovery.view.status, 'ok');
  assert.equal(discovery.view.counts.present, 28);
  assert.equal(discovery.view.receipts.total, 1);
  await discovery.advanceTo(base + 11 * minute);
  assert.equal(discovery.view.receipts.total, undefined);
  assert.equal(discovery.view.counts.present, 28);

  await discovery.advanceTo(base + 30 * minute - 1);
  assert.equal(discovery.view.counts.present, 28);
  await discovery.advanceTo(base + 30 * minute);
  assert.equal(discovery.view.status, 'stale');
  assert.equal(discovery.view.counts, null);
});

test('mounted WebSocket unknown snapshot preserves prior alerts but gates live counts', async t => {
  const discovery = mountDiscovery();
  t.after(() => discovery.stop());
  await discovery.mount();
  await discovery.push(sample({ observation_age_s: 0, status: "up" }));
  assert.equal(discovery.stale, false);
  assert.equal(discovery.liveUpRatio, 100);
  assert.ok(discovery.receiptAt > 0);
  assert.equal(discovery.projectAge({observation_age_s: 480, snapshot_age_s: 240, snapshot_received_at: base + 240 * 1000}), 480);
  assert.equal(discovery.liveSampledCount, 1);
  assert.equal(discovery.liveUpCount, 1);
  assert.equal(discovery.liveReachableCount, 1);
  const previousAlerts = discovery.alertCount;
  await discovery.pushMalformedState({dataState: "KNOWN", ts: base / 1000});
  assert.equal(discovery.stale, false);
  assert.equal(discovery.alertCount, previousAlerts + 1);
  await discovery.advanceTo(base + 15 * minute + 1);
  assert.equal(discovery.stale, true);
  assert.equal(discovery.liveUpRatio, null);
  assert.equal(discovery.liveUpCount, null);
  assert.equal(discovery.liveReachableCount, null);
  assert.equal(discovery.liveHostCount, null);
  assert.equal(discovery.liveSampledCount, 0);
  await discovery.pushMalformedState();
  assert.equal(discovery.stale, true);
  assert.equal(discovery.dataState, "UNKNOWN");
  assert.equal(discovery.liveHostCount, null);
  assert.deepEqual(discovery.view, null);
  assert.equal(discovery.alertCount, previousAlerts + 1);
  await discovery.pushPartial();
  assert.equal(discovery.carriedForward, true);
});

test('failed, stale, and malformed device samples hide counts while valid receipts stay visible', async t => {
  const discovery = mountDiscovery();
  t.after(() => discovery.stop());
  for (const overrides of [
    { status: 'error' }, { status: 'unavailable' }, { status: 'invalid' }, { status: 'stale' },
    { fresh_until: iso(base) }, { fresh_until: 'not-a-timestamp' },
  ]) {
    await discovery.push(sample(overrides));
    assert.equal(discovery.view.counts, null, JSON.stringify(overrides));
    assert.equal(discovery.view.receipts.total, 1);
  }
});

test('new discovery samples replace the expiration deadline without delaying receipt expiration', async t => {
  const discovery = mountDiscovery();
  t.after(() => discovery.stop());
  await discovery.push(sample({ fresh_until: iso(base + minute) }));
  await discovery.advanceTo(base + minute / 2);
  await discovery.push(sample({ fresh_until: iso(base + 2 * minute) }));

  await discovery.advanceTo(base + minute);
  assert.equal(discovery.view.counts.present, 28);
  await discovery.advanceTo(base + 2 * minute);
  assert.equal(discovery.view.status, 'stale');
  assert.equal(discovery.view.counts, null);
  assert.equal(discovery.view.receipts.total, 1);
  await discovery.advanceTo(base + 11 * minute);
  assert.equal(discovery.view.receipts.total, undefined);
});

/* ── 产品入口目录：过期必须保留导航链接，未知/错误必须不展示 ── */

const decodeEntities = value => String(value)
  .replace(/&quot;/g, '"').replace(/&#39;/g, "'")
  .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');

const makeDecoderElement = () => {
  const element = { _html: '', children: [] };
  Object.defineProperty(element, 'innerHTML', {
    get() { return element._html; },
    set(value) {
      element._html = String(value);
      const match = /<div foo="([^"]*)"/.exec(element._html);
      element.children = [{ getAttribute: name => (name === 'foo' ? (match ? match[1] : '') : null) }];
    },
  });
  Object.defineProperty(element, 'textContent', {
    get() { return decodeEntities(element._html.replace(/<[^>]*>/g, '')); },
    set(value) { element._html = String(value); },
  });
  return element;
};

function compileProductEntryBlock() {
  const html = read('index.html');
  const start = html.indexOf('<section class="center-section" aria-label="工具入口目录">');
  assert.ok(start >= 0, '产品入口区块必须存在');
  let depth = 0;
  let index = start;
  for (; index < html.length; index += 1) {
    if (html.startsWith('<section', index)) { depth += 1; index += 7; continue; }
    if (html.startsWith('</section>', index)) {
      depth -= 1;
      index += 8;
      if (depth === 0) break;
      continue;
    }
  }
  const context = createContext({ console, document: { createElement: () => makeDecoderElement() } });
  const vue = runInContext(`${read('vendor/vue.global.prod.js')}\nVue`, context);
  return vue.compile(html.slice(start, index + 1));
}

function renderProductEntries(render, overrides) {
  const entry = {
    id: 'hawkui-fleet', label: 'HawkUI', role: 'ops', owner_state: 'KNOWN',
    href: 'http://127.0.0.1:9100', access: 'web',
    probe: { state: 'KNOWN', observed_at: Math.floor(Date.now() / 1000), reason: 'ok' }, stale_after_s: 60,
  };
  const state = {
    center: { productEntriesState: 'KNOWN' },
    productEntriesStale: true,
    productEntryGroups: { fleetOps: [entry], monitoring: [entry], governance: [entry], unverified: [entry] },
    entryProbeNote: () => '观测过期 · 仅作历史参考',
    fmtAge: seconds => String(seconds),
    ...overrides,
  };
  const collected = { anchors: 0, notes: 0, text: [] };
  const walk = node => {
    if (node == null || typeof node === 'boolean') return;
    if (Array.isArray(node)) { node.forEach(walk); return; }
    if (typeof node === 'string' || typeof node === 'number') { collected.text.push(String(node)); return; }
    if (node.type === 'a') collected.anchors += 1;
    if (node.type === 'p') collected.notes += 1;
    if (node.children) walk(node.children);
  };
  walk(render.call(null, state, {}));
  collected.joined = collected.text.join('');
  return collected;
}

test('stale product-entry observations keep navigation links and mark them expired', () => {
  const render = compileProductEntryBlock();
  const stale = renderProductEntries(render, { productEntriesStale: true });
  assert.equal(stale.anchors, 4, '过期时必须保留已验证的导航入口');
  assert.equal(stale.notes, 1, '过期说明必须同时出现');
  assert.match(stale.joined, /入口观测已过期/);

  const fresh = renderProductEntries(render, { productEntriesStale: false });
  assert.equal(fresh.anchors, 4);
  assert.equal(fresh.notes, 0, '新鲜时不应出现过期说明');
});

test('unknown or errored product-entry catalog never renders unverified links', () => {
  const render = compileProductEntryBlock();
  for (const productEntriesState of ['UNKNOWN', 'ERROR']) {
    const rendered = renderProductEntries(render, { center: { productEntriesState } });
    assert.equal(rendered.anchors, 0, `${productEntriesState} 不得渲染入口链接`);
    assert.equal(rendered.notes, 1);
  }
});

test('reachable and healthy counts stay distinct for hosts that sampled with breaches', async t => {
  const discovery = mountDiscovery();
  t.after(() => discovery.stop());
  await discovery.mount();
  // 一台无越线(up) + 两台有样本但越线(crit/warn): 可达 3 台, 健康(无越线) 1 台。
  const hosts = {
    "infra-ops-01": { id: "infra-ops-01", status: "up", observation_age_s: 0 },
    "infra-ops-02": { id: "infra-ops-02", status: "crit", breaches: { cpu_used_pct: "crit" }, observation_age_s: 0 },
    "infra-ops-03": { id: "infra-ops-03", status: "warn", breaches: { mem_used_pct: "warn" }, observation_age_s: 0 },
  };
  await discovery.emit({ type: "snapshot", hosts, ts: base / 1000, age_s: 0, stale_after_s: 900,
    collection_scope: "full", selected_host_ids: Object.keys(hosts), collector: "test" });
  assert.equal(discovery.liveSampledCount, 3);
  assert.equal(discovery.liveReachableCount, 3, '有样本即算可达, 越线不等于不可达');
  assert.equal(discovery.liveUpCount, 1, '健康口径只数无越线主机');
  assert.equal(discovery.liveUpRatio, 100, '可达率分母是采样主机数');
});


test('current fault and threshold summaries retire individually aged hosts while other hosts stay fresh', async t => {
  const discovery = mountDiscovery();
  t.after(() => discovery.stop());
  await discovery.mount();
  const hosts = {
    healthy: {status: 'up', observation_age_s: 0},
    oldDown: {status: 'down', fault_layer: 'fault', observation_age_s: 895},
    oldWarn: {status: 'warn', fault_layer: 'fault', observation_age_s: 895},
    oldTransient: {status: 'timeout', fault_layer: 'transient', observation_age_s: 895},
    freshDown: {status: 'down', fault_layer: 'fault', observation_age_s: 0},
    expired: {status: 'down', fault_layer: 'fault', observation_age_s: 901},
    carried: {status: 'down', fault_layer: 'fault', observation_age_s: 0, carried_forward: true},
    undated: {status: 'crit', fault_layer: 'fault'},
    future: {status: 'crit', fault_layer: 'fault', observation_age_s: -1},
  };
  const custom_alerts = [{host: 'oldWarn', metric: 'mem_used_pct', severity: 'warn'},
    {host: 'expired', metric: 'cpu_used_pct', severity: 'crit'}];
  await discovery.emit({type: 'snapshot', hosts, ts: base / 1000, age_s: 0, stale_after_s: 900,
    data_state: 'KNOWN', custom_alerts});
  assert.equal(discovery.stale, false);
  assert.equal(discovery.liveHostCount, 5);
  assert.deepEqual(discovery.currentSummary.attention.sort(), ['freshDown', 'oldDown', 'oldWarn']);
  assert.deepEqual(discovery.currentSummary.breakdown, {down: 2, timeout: 0, noaccess: 0, metric: 1});
  assert.equal(discovery.currentSummary.faults, 3);
  assert.equal(discovery.currentSummary.transient, 1);
  assert.equal(discovery.currentSummary.thresholds, 1);
  assert.equal(discovery.currentSummary.down, 2);
  await discovery.advanceTo(base + 6000);
  assert.equal(discovery.stale, false);
  assert.equal(discovery.liveHostCount, 2);
  assert.deepEqual(discovery.currentSummary.attention, ['freshDown']);
  assert.equal(discovery.currentSummary.faults, 1);
  assert.equal(discovery.currentSummary.transient, 0);
  assert.equal(discovery.currentSummary.thresholds, 0);
  assert.equal(discovery.currentSummary.down, 1);
  assert.deepEqual(discovery.currentSummary.breakdown, {down: 1, timeout: 0, noaccess: 0, metric: 0});
  // The same host may rejoin current counts when a genuinely new sample arrives.
  await discovery.emit({type: 'snapshot', hosts: {...hosts, oldWarn: {...hosts.oldWarn, observation_age_s: 0}},
    ts: (base + 6000) / 1000, age_s: 0, stale_after_s: 900, data_state: 'KNOWN', custom_alerts});
  assert.ok(discovery.currentSummary.attention.includes('oldWarn'));
});


test('rendered metric summary separates breaches from unreachable or unmeasured hosts', async t => {
  const discovery = mountDiscovery();
  t.after(() => discovery.stop());
  await discovery.mount();
  const statuses = ['up', 'warn', 'crit', 'down', 'timeout', 'noaccess', 'relay_unreachable', 'skipped', 'unknown'];
  const hosts = Object.fromEntries(statuses.map(status => [status, {status, observation_age_s: 0}]));
  await discovery.emit({type: 'snapshot', hosts, ts: base / 1000, age_s: 0, stale_after_s: 900, data_state: 'KNOWN'});
  assert.equal(discovery.liveHostCount, 9);
  assert.equal(discovery.liveReachableCount, 4, '原节点可达口径保留');
  assert.equal(discovery.metricSummaryText(), '无越线 1 · 越线 2 · 指标未知 6');
  assert.equal(discovery.relaySummaryText(), '其中仅节点在线、采集路径不可达 1 台');
  await discovery.advanceTo(base + 900001);
  assert.equal(discovery.metricSummaryText(), '健康数未知');
  assert.equal(discovery.relaySummaryText(), null);
});

test('heartbeat beam shows unknown pattern instead of last-known status when snapshot untrusted', async t => {
  const discovery = mountDiscovery();
  t.after(() => discovery.stop());
  await discovery.mount();
  // 先推送一份已知的、状态各异的快照。
  const hosts = {
    "infra-ops-01": { id: "infra-ops-01", status: "up", observation_age_s: 0 },
    "infra-ops-02": { id: "infra-ops-02", status: "down", observation_age_s: 0 },
    "infra-ops-03": { id: "infra-ops-03", status: "crit", observation_age_s: 0 },
  };
  await discovery.emit({ type: "snapshot", hosts, ts: base / 1000, age_s: 0, stale_after_s: 900,
    collection_scope: "full", selected_host_ids: Object.keys(hosts), collector: "test" });
  assert.deepEqual(discovery.pulseTones, ["crit", "crit", "ok"], 'KNOWN 快照下横梁按当前状态着色');
  assert.ok(discovery.pulseTitles[2].includes("正常"), 'KNOWN 下用状态文案');

  // 再推一份读取失败/未知的快照 ⇒ 全部格变 unknown 纹样, 不再显示 last-known 状态色。
  await discovery.pushMalformedState({ dataState: "UNKNOWN" });
  assert.ok(discovery.pulseTones.length > 0);
  assert.ok(discovery.pulseTones.every(tone => tone === "unknown"),
    `未知快照下所有格都必须是 unknown 纹样, 实际 ${JSON.stringify(discovery.pulseTones)}`);
  assert.ok(discovery.pulseTitles.every(title => title.includes("状态未知")),
    '未知快照下 title 不得再宣称当前状态');
});
