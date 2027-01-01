import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { createContext, runInContext } from 'node:vm';

const read = path => readFileSync(new URL(`../hawkui/web/${path}`, import.meta.url), 'utf8');
const appSource = read('app.js');
const vueSource = read('vendor/vue.global.prod.js');

function startOverview(serviceFetch) {
  const intervals = new Map();
  const mounts = [];
  const unmounts = [];
  const requests = [];
  let requestCount = 0;
  const context = createContext({
    AbortController,
    WebSocket: class { close() {} },
    location: { protocol: 'http:', host: 'localhost' },
    window: { addEventListener() {} },
    document: { createElement: () => ({}), getElementById: () => null },
    setTimeout, clearTimeout,
    setInterval(callback, delay) {
      const token = Symbol();
      intervals.set(token, { callback, delay });
      return token;
    },
    clearInterval: token => intervals.delete(token),
    fetch(url, options) {
      if (url === '/api/service-health') {
        requestCount += 1;
        requests.push(options);
      }
      return serviceFetch(url, options);
    },
  });
  const vue = runInContext(`${vueSource}\nVue`, context);
  const scope = vue.effectScope();
  let setup;
  context.Vue = {
    ...vue,
    createApp: component => ({ mount: () => { setup = scope.run(component.setup); } }),
    onMounted: callback => mounts.push(callback),
    onBeforeUnmount: callback => unmounts.push(callback),
  };
  runInContext(appSource, context);
  for (const mount of mounts) mount();

  return {
    setup, intervals,
    centerTs: () => setup.centerTs.value,
    centerSampleAt: () => setup.centerSampleAt.value,
    get centerState() { return setup.centerState.value; },
    centerInFlight: () => setup.centerInFlight.value,
    calls: () => setup.centerCalls(),
    requestsTotal: () => requestCount,
    serviceRequests: () => requests,
    poll() { return [...intervals.values()].find(({ callback }) => callback.toString().includes("loadServiceHealth")); },
    helpers() { return runInContext("({ expireServiceHealth, passiveFleetCoverage, expireNetworkLayer })", context); },
    centerPoll() { return [...intervals.values()].find(({ callback }) => callback.toString().includes('loadCenter')); },
    get centerCallCount() { return setup.centerCalls(); },
    async tab(name) { setup.tab.value = name; await vue.nextTick(); },
    stop() { unmounts.splice(0).forEach(callback => callback()); scope.stop(); },
  };
}

const response = data => ({ ok: true, json: async () => data });
const settle = () => new Promise(resolve => setImmediate(resolve));

test('center polling ignores an older response that completes after a newer observation', async t => {
  const pending = new Map();
  const overview = startOverview(url => new Promise(resolve => {
    const queue = pending.get(url) || [];
    queue.push(resolve);
    pending.set(url, queue);
  }));
  t.after(overview.stop);
  const earlier = overview.setup.loadCenter();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(pending.get("/api/ops-center").length, 1);
  const later = overview.setup.loadCenter();
  await new Promise(resolve => setImmediate(resolve));
  const center = ts => ({
    ts,
    firing_details: {state: "KNOWN", items: []},
    prometheus: {state: "NORMAL", up: 1, total: 1, down: []},
    rules: {state: "NORMAL", total: 0, firing: [], errors: []},
    services: {state: "NORMAL", total: 1, up: 1, down: []},
    guards: [],
  });
  const settleCenter = (index, value) => {
    for (const url of ["/api/ops-health", "/api/ops-firing", "/api/ops-changes", "/api/ops-backup", "/api/product/entries"]) {
      pending.get(url)[index](response(url === "/api/product/entries" ? {schema_version: 1, state: "UNKNOWN", entries: []} : url === "/api/ops-health" ? {deps: {}} : url === "/api/ops-firing" ? {firing: []} : url === "/api/ops-changes" ? {recent: []} : {primary: {}, backup: {}}));
    }
    pending.get("/api/ops-center")[index](response(value));
  };
  assert.equal(overview.calls(), 2);
  assert.equal(overview.centerInFlight(), 2);
  settleCenter(1, center(2));
  await later;
  assert.equal(overview.setup.centerTs.value, 2);
  await new Promise(resolve => setImmediate(resolve));
  settleCenter(0, center(1));
  await earlier;
  assert.equal(overview.setup.centerTs.value, 2);
  assert.equal(overview.setup.firingDetailUnavailable.value, false);
});

test('Overview polls immediately, avoids concurrent requests, and refreshes on return', async t => {
  let finish;
  const overview = startOverview((url) => url === "/api/service-health" ? new Promise(resolve => { finish = resolve; }) : Promise.resolve(response({groups: [], thresholds: []})));
  t.after(overview.stop);

  await new Promise(resolve => setImmediate(resolve));
  assert.equal(overview.requestsTotal(), 1);
  const poll = overview.poll();
  assert.ok(poll);
  poll.callback();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(overview.requestsTotal(), 1);

  finish(response({ state: 'FRESH', age_seconds: 42, endpoints: {
    'infra-net-01-coredns': { status: 'DEGRADED', checks: { udp: 'PASS', tcp: 'TIMEOUT' } },
  } }));
  await settle();
  assert.equal(overview.setup.serviceHealth.value?.state, 'FRESH');
  assert.equal(overview.serviceRequests()[0].signal.aborted, false);
  assert.equal(overview.setup.serviceHealth.value?.age_seconds, 42);
  assert.equal(overview.setup.serviceHealth.value?.endpoints['infra-net-01-coredns'].checks.tcp, 'TIMEOUT');

  const requestsBeforeAdmin = overview.requestsTotal();
  await overview.tab('admin');
  await new Promise(resolve => setImmediate(resolve));
  assert.ok(overview.centerPoll());
  assert.equal(overview.centerCallCount, 1);
  assert.equal(overview.requestsTotal(), requestsBeforeAdmin);

  await overview.tab('overview');
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(overview.centerCallCount, 1);
  assert.equal(overview.requestsTotal(), requestsBeforeAdmin + 1);
  overview.stop();
  assert.equal(overview.poll(), undefined);
  finish(response({ state: 'DISABLED' }));
  await settle();
  assert.equal(overview.setup.serviceHealth.value?.state, 'FRESH');
});

test('Overview preserves stale and failure states and recovers from failed fetches', async t => {
  const outcomes = [
    () => response({ state: 'STALE', age_seconds: 360 }),
    () => { throw new Error('disconnected'); },
    () => ({ ok: false, json: async () => ({ state: 'FRESH' }) }),
    () => ({ ok: true, json: async () => { throw new SyntaxError('bad JSON'); } }),
    () => ({ ok: false, json: async () => ({ state: 'FRESH' }) }),
    () => response({ state: 'FRESH', age_seconds: 42 }),
    () => response({ state: 'DISABLED' }),
  ];
  const overview = startOverview((url) => {
    if (url !== "/api/service-health") return Promise.resolve(response({groups: [], thresholds: []}));
    const outcome = outcomes.shift();
    return Promise.resolve(outcome ? outcome() : response({ state: 'FRESH', age_seconds: 42 }));
  });
  t.after(overview.stop);

  await settle();
  assert.equal(overview.setup.serviceHealth.value.state, 'STALE');
  assert.equal(outcomes.length, 6);
  for (let index = 0; index < 6; index += 1) {
    overview.poll().callback();
    await settle();
    await settle();
    const actual = overview.setup.serviceHealth.value.state;
    assert.equal(outcomes.length, 5 - index);
    const expected = index < 4 ? 'UNAVAILABLE' : index === 4 ? 'FRESH' : 'DISABLED';
    assert.equal(actual, expected);
  }
});

test('center failure after an applied success keeps the latest successful timestamp', async t => {
  const pending = [];
  const overview = startOverview(url => new Promise(resolve => pending.push({ url, resolve })));
  t.after(overview.stop);

  const centerPayload = ts => ({
    ts,
    firing_details: {state: "KNOWN", items: []},
    prometheus: {state: "NORMAL", up: 1, total: 1, down: []},
    rules: {state: "NORMAL", total: 0, firing: [], errors: []},
    services: {state: "NORMAL", total: 1, up: 1, down: []},
    guards: [],
  });
  const sidePayload = url => url === "/api/product/entries" ? {schema_version: 1, state: "UNKNOWN", entries: []}
    : url === "/api/ops-health" ? {deps: {}}
    : url === "/api/ops-firing" ? {firing: []}
    : url === "/api/ops-changes" ? {recent: []}
    : {primary: {}, backup: {}};

  // 旧请求 A 先发出、此刻尚无成功记录（priorCenterTs = 0）。
  const older = overview.setup.loadCenter();
  await new Promise(resolve => setImmediate(resolve));
  const olderBatch = pending.splice(0);
  // 新请求 B 在 A 应用之前发出 ⇒ B 开始时捕获的 priorCenterTs 仍是 0。
  const newer = overview.setup.loadCenter();
  await new Promise(resolve => setImmediate(resolve));
  const newerBatch = pending.splice(0);

  // A 先成功应用 ts=2000。
  for (const { url, resolve } of olderBatch) {
    resolve(url === "/api/ops-center" ? response(centerPayload(2000)) : response(sidePayload(url)));
  }
  await older;
  assert.equal(overview.setup.centerTs.value, 2000);

  // B 之后才失败返回 ⇒ 失败路径必须沿用最新已应用的 2000，而不是请求开始时的 0。
  for (const { url, resolve } of newerBatch) {
    resolve(url === "/api/ops-center" ? { ok: false, json: async () => ({}) } : response(sidePayload(url)));
  }
  await newer;
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(overview.setup.center.value.dataState, "UNKNOWN");
  assert.equal(
    overview.setup.center.value.lastSuccessfulCenterTs,
    2000,
    '失败路径必须沿用最新已应用的成功时间戳, 不得回退到请求开始时的旧值',
  );
  assert.equal(overview.setup.centerTs.value, 2000);
});

test('mounted setup exposes product-entry staleness so the template can render its warning', async t => {
  const overview = startOverview(url => Promise.resolve(response({groups: [], thresholds: []})));
  t.after(overview.stop);
  await settle();
  assert.ok(overview.setup.productEntriesStale, 'productEntriesStale 必须暴露给模板');
  assert.equal(overview.setup.productEntriesStale.value, false);
  overview.setup.center.value = {
    ...overview.setup.center.value,
    productEntriesState: 'KNOWN',
    productEntriesReceivedAt: Date.now(),
    productEntries: [{
      id: 'hawkui', domain: 'fleet-ops', label: 'HawkUI', role: 'ops', owner_state: 'KNOWN',
      href: 'http://127.0.0.1:3000', access: 'web', stale_after_s: 60,
      probe: {state: 'KNOWN', observed_at: 1, reason: 'ok'},
    }],
  };
  assert.equal(overview.setup.productEntriesStale.value, true);
  assert.match(overview.setup.entryProbeNote(overview.setup.center.value.productEntries[0]), /观测过期/);
});

test('service health samples expire locally at observed_at + ttl_seconds', async t => {
  const overview = startOverview(url => url === "/api/service-health"
    ? Promise.resolve(response({ state: 'FRESH', age_seconds: 10 }))
    : Promise.resolve(response({groups: [], thresholds: []})));
  t.after(overview.stop);
  const helpers = overview.helpers();
  const future = { state: "FRESH", observed_at: 1000, ttl_seconds: 60, endpoints: { a: { status: "PASS", checks: {} } } };
  assert.equal(helpers.expireServiceHealth(future, 1059_999).state, "FRESH");
  const expired = helpers.expireServiceHealth(future, 1060_000);
  assert.equal(expired.state, "STALE");
  assert.equal(expired.age_seconds, 60);
  assert.equal(expired.endpoints, undefined, "过期后不得继续展示端点结论");
  assert.deepEqual(helpers.expireServiceHealth({ state: "DISABLED" }, 1060_000), { state: "DISABLED" });
  assert.equal(helpers.expireServiceHealth({ state: "FRESH", observed_at: 1000 }, 2000_000).state, "FRESH",
    "缺 ttl 的旧样本不猜过期");

  // 1s 新鲜度 tick 必须在没有新 HTTP 响应时也生效。
  const tick = [...overview.intervals.values()].find(({ callback }) => callback.toString().includes("expireServiceHealth"));
  assert.ok(tick, "新鲜度 tick 必须调用样本过期逻辑");
  overview.setup.serviceHealth.value = { state: "FRESH", observed_at: Math.floor(Date.now() / 1000) - 700,
    ttl_seconds: 660, endpoints: { a: { status: "PASS", checks: {} } } };
  tick.callback();
  assert.equal(overview.setup.serviceHealth.value.state, "STALE");
});

test('topology marks itself unavailable when its read fails and recovers on success', async t => {
  let payload = { ok: false, json: async () => ({}) };
  const overview = startOverview((url) => {
    if (url === "/api/topology") return Promise.resolve(payload);
    return Promise.resolve(response({groups: [], thresholds: []}));
  });
  t.after(overview.stop);
  await settle();
  await overview.setup.loadTopo();
  assert.equal(overview.setup.topoUnavailable.value, true, '读取失败必须标为不可用');
  assert.equal(overview.setup.topoStale.value, true, '快照未知或读取失败时拓扑必须标为过期');
  assert.equal(overview.setup.topoTotals.value.total, 0);

  payload = response({ type: 'topology', ts: Math.floor(Date.now() / 1000), hub: 'h1', links: [], nodes: [
    { id: 'h1', name: 'a', zone: 'z1', tier: 'T1', status: 'up' },
    { id: 'h2', name: 'b', zone: 'z1', tier: 'T1', status: 'crit' },
  ] });
  await overview.setup.loadTopo();
  assert.equal(overview.setup.topoUnavailable.value, false, '读取成功后必须恢复可用');
  assert.ok(Number.isFinite(overview.setup.topoObservedAt.value), '成功读取必须记录观测时刻');
  // 快照本身仍未知(测试里没有 WS 样本) ⇒ 拓扑仍标为过期, 这是正确语义。
  assert.equal(overview.setup.topoStale.value, true, '快照未知时即使拓扑读成功也须标为过期');
});

test('topology goes stale when its sample is older than the freshness clock', async t => {
  const overview = startOverview((url) => {
    if (url === "/api/topology") {
      return Promise.resolve(response({ type: 'topology', ts: Math.floor(Date.now() / 1000), hub: 'h1', links: [], nodes: [
        { id: 'h1', name: 'a', zone: 'z1', tier: 'T1', status: 'up' } ] }));
    }
    return Promise.resolve(response({groups: [], thresholds: []}));
  });
  t.after(overview.stop);
  await settle();
  await overview.setup.loadTopo();
  assert.equal(overview.setup.topoUnavailable.value, false);
  assert.ok(overview.setup.topoStale, 'topoStale 必须暴露给模板');
});

test('independent service sections survive core expiry only until their own reviewed deadline', async t => {
  const overview = startOverview(url => Promise.resolve(response({groups: [], thresholds: []})));
  t.after(overview.stop);
  await settle();
  const {expireServiceHealth} = overview.helpers();
  const source = { state: "FRESH", observed_at: 1000, ttl_seconds: 660, endpoints: { a: {status: "PASS"} },
    coverage: { observed: 1 }, access_path: "a-ssh",
    role_health: {state: "FRESH", published_at: 1060, roles: {}},
    unit_service_health: {state: "FRESH", observed_at: 1060, hosts: {}},
    listener_inventory: {state: "FRESH", observed_at: 1060, nodes: {}},
    section_valid_until_epoch: {role_health: 1720, unit_service_health: 1720, listener_inventory: 1720} };
  assert.equal(expireServiceHealth(source, 1659999).endpoints.a.status, "PASS");
  const atCoreBoundary = expireServiceHealth(source, 1660000);
  assert.equal(atCoreBoundary.state, "STALE");
  assert.equal(atCoreBoundary.endpoints, undefined);
  assert.equal(atCoreBoundary.coverage, undefined);
  assert.equal(atCoreBoundary.access_path, "a-ssh");
  for (const key of ["role_health", "unit_service_health", "listener_inventory"]) {
    assert.equal(atCoreBoundary[key].state, "FRESH", key);
    assert.equal(expireServiceHealth(atCoreBoundary, 1719999)[key].state, "FRESH", key);
    assert.equal(expireServiceHealth(atCoreBoundary, 1720000)[key].state, "STALE", key);
  }
  const ended = expireServiceHealth(atCoreBoundary, 1720000);
  assert.equal(ended.role_health.roles, undefined);
  assert.equal(ended.unit_service_health.hosts, undefined);
  assert.equal(ended.listener_inventory.nodes, undefined);
  const legacy = {...source};
  delete legacy.section_valid_until_epoch;
  assert.equal(expireServiceHealth(legacy, 1660000).role_health.state, "UNAVAILABLE");
});

test('section earlier expiry does not retire a still current core, and delayed fresh response is retired on receipt', async t => {
  let finish;
  const overview = startOverview(url => url === "/api/service-health"
    ? new Promise(resolve => {finish = resolve;})
    : Promise.resolve(response({groups: [], thresholds: []})));
  t.after(overview.stop);
  await settle();
  const {expireServiceHealth} = overview.helpers();
  const early = {state: "FRESH", observed_at: 1000, ttl_seconds: 660, endpoints: {a: {status: "PASS"}},
    role_health: {state: "FRESH", published_at: 900, roles: {}},
    section_valid_until_epoch: {role_health: 1560}};
  const observed = expireServiceHealth(early, 1560000);
  assert.equal(observed.endpoints.a.status, "PASS");
  assert.equal(observed.role_health.state, "STALE");
  const now = Math.floor(Date.now()/1000);
  finish(response({state: "FRESH", observed_at: now-700, ttl_seconds: 660, endpoints: {a: {status: "PASS"}},
    listener_inventory: {state: "FRESH", observed_at: now-60, nodes: {}},
    section_valid_until_epoch: {listener_inventory: now+600}}));
  await settle();
  assert.equal(overview.setup.serviceHealth.value.state, "STALE");
  assert.equal(overview.setup.serviceHealth.value.endpoints, undefined);
  assert.equal(overview.setup.serviceHealth.value.listener_inventory.state, "FRESH");
});

test('section freshness metadata fails closed and does not promote fallback evidence', async t => {
  const overview = startOverview(url => Promise.resolve(response({groups: [], thresholds: []})));
  t.after(overview.stop);
  await settle();
  const {expireServiceHealth} = overview.helpers();
  const core = {state: "FRESH", observed_at: 1000, ttl_seconds: 660, endpoints: {a: {status: "PASS"}},
    listener_inventory: {state:"FRESH", observed_at: 1060, nodes:{}}, section_valid_until_epoch: {}};
  assert.equal(expireServiceHealth(core, 1600000).listener_inventory.state, "UNAVAILABLE");
  const fallback = {...core, access_path:"m6-ssh", section_valid_until_epoch:{listener_inventory:1720}};
  assert.equal(expireServiceHealth(fallback, 1660001).access_path, "m6-ssh");
  assert.equal(expireServiceHealth(fallback, 1660001).listener_inventory.state, "UNAVAILABLE");
  const independent = {...core, state:"STALE", section_valid_until_epoch:{listener_inventory:1720}};
  delete independent.endpoints;
  assert.equal(expireServiceHealth(independent, 1660001).listener_inventory.state, "FRESH");
  assert.equal(expireServiceHealth(independent, 1720001).listener_inventory.state, "STALE");
});

test('domain tablist moves selection and focus with arrow, home and end keys', async t => {
  const overview = startOverview(() => Promise.resolve(response({})));
  t.after(overview.stop);
  overview.setup.domains.value = { domains: {
    compute: { key: 'compute', label: '算力', summary: { total: 0 } },
    storage: { key: 'storage', label: '存储', summary: { total: 0 } },
    network: { key: 'network', label: '网络', summary: { total: 0 } },
  } };
  const ctx = overview.setup;
  const ev = key => ({ key, preventDefault() {} });
  ctx.onDomTabKeydown(ev('ArrowRight'), 'compute');
  assert.equal(ctx.domainKey.value, 'storage');
  ctx.onDomTabKeydown(ev('ArrowRight'), 'storage');
  assert.equal(ctx.domainKey.value, 'network');
  ctx.onDomTabKeydown(ev('ArrowRight'), 'network');
  assert.equal(ctx.domainKey.value, 'compute', '方向键循环到首项');
  ctx.onDomTabKeydown(ev('End'), 'compute');
  assert.equal(ctx.domainKey.value, 'network');
  ctx.onDomTabKeydown(ev('Home'), 'network');
  assert.equal(ctx.domainKey.value, 'compute');
  let prevented = false;
  ctx.onDomTabKeydown({ key: 'a', preventDefault() { prevented = true; } }, 'compute');
  assert.equal(ctx.domainKey.value, 'compute');
  assert.equal(prevented, false, '不相关按键不得被劫持');
});

test('domains projection staleness follows its snapshot metadata and page freshness', async t => {
  const now = Date.now();
  const reading = (overrides = {}) => ({ type: 'observation_domains', generated_at: Math.floor(now / 1000),
    sample_period_s: 300, stale_after_s: 600,
    source: { ts: Math.floor(now / 1000), age_s: 5, stale: false, data_state: 'KNOWN', state_error: null },
    domains: { compute: { key: 'compute', label: '算力', summary: { total: 0 } } },
    ...overrides });

  const overview = startOverview(url => url === '/api/domains'
    ? Promise.resolve(response(reading()))
    : Promise.resolve(response({ groups: [], thresholds: [] })));
  t.after(overview.stop);
  overview.setup.domainKey.value = 'compute';

  // 失败读取 -> 未知
  overview.setup.domains.value = null;
  assert.equal(overview.setup.domainsStale.value, true, '未读取到投影时必须标为未知');

  // 快照未知 -> 即使投影刚取到也未知
  overview.setup.domains.value = reading({ source: { ts: null, stale: true, data_state: 'UNKNOWN', state_error: 'invalid_snapshot' } });
  overview.setup.domainsObservedAt.value = Date.now();
  assert.equal(overview.setup.domainsStale.value, true);

  // 快照正常 -> 当前
  overview.setup.domains.value = reading();
  overview.setup.domainsObservedAt.value = Date.now();
  assert.equal(overview.setup.domainsStale.value, false);

  // 本地过去 stale_after_s 后自行过期
  const tick = [...overview.intervals.values()].find(({ callback }) => callback.toString().includes('freshnessClock'));
  assert.ok(tick, '新鲜度 tick 必须存在');
  tick.callback();
  overview.setup.domainsObservedAt.value = now - 601_000;
  assert.equal(overview.setup.domainsStale.value, true, '投影刚过期后本地即标为未知');
});

test('entering the domains tab keeps a live domains poll interval', async t => {
  const overview = startOverview(() => Promise.resolve(response({ groups: [], thresholds: [] })));
  t.after(overview.stop);
  const countDomainsPolls = () => [...overview.intervals.values()]
    .filter(({ callback }) => callback.toString().includes('loadDomains')).length;

  overview.setup.tab.value = 'domains';
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(countDomainsPolls(), 1, '观察域 tab 必须有且只有一个 30s 轮询(不得被其他轮询误清)');

  overview.setup.tab.value = 'overview';
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(countDomainsPolls(), 0, '离开观察域后轮询应停');

  overview.setup.tab.value = 'domains';
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(countDomainsPolls(), 1, '再次进入观察域后轮询必须恢复');
});

test('service health polling does not own the domains timer', async t => {
  const app = read('app.js');
  const block = app.slice(app.indexOf('function syncServiceHealthPolling()'));
  const end = block.indexOf('}');
  assert.ok(!block.slice(0, end).includes('domainsTimer'), '服务健康轮询不得清理观察域定时器');
});

test('network facility layer expires locally at observed_at + ttl_seconds', async t => {
  const overview = startOverview(() => Promise.resolve(response({ groups: [], thresholds: [] })));
  t.after(overview.stop);
  const { expireNetworkLayer } = overview.helpers();
  const fresh = { state: 'FRESH', observed_at: 1000, ttl_seconds: 120, devices: [], segments: [] };
  assert.equal(expireNetworkLayer(fresh, 1_119_999).state, 'FRESH');
  const expired = expireNetworkLayer(fresh, 1_120_000);
  assert.equal(expired.state, 'STALE', '超过 ttl 必须降级');
  assert.equal(expired.reason, '观测已过期（后台尚未刷新）');
  assert.equal(expireNetworkLayer({ state: 'UNAVAILABLE' }, 2_000_000).state, 'UNAVAILABLE');
  assert.equal(expireNetworkLayer({ state: 'FRESH', observed_at: 1000 }, 2_000_000).state, 'FRESH',
    '缺 ttl 的旧样本不猜过期');
});

test('network facility counts and device states show unknown when the layer is not fresh', async t => {
  const now = Math.floor(Date.now() / 1000);
  const fresh = { state: 'FRESH', observed_at: now, ttl_seconds: 120, vantage: 'm',
    segments: [{ iface: 'en0', cidr: '10.0.0.0/24', gateway: '10.0.0.1', neighbors: 2, alive: 2, hosts: 1, facilities: 1, managed: 0, unregistered: 0 }],
    devices: [{ ip: '10.0.0.5', kind: 'unregistered', alive: true, alive_at: now }],
    gateways: [{ ip: '10.0.0.1' }], unregistered: [{ ip: '10.0.0.5', kind: 'unregistered', alive: true }] };
  const overview = startOverview((url) => url === '/api/network'
    ? Promise.resolve(response(fresh))
    : Promise.resolve(response({ groups: [], thresholds: [] })));
  t.after(overview.stop);
  await settle();
  await overview.setup.loadNetwork();
  assert.equal(overview.setup.netLayerFresh.value, true, '新鲜观测必须可用');
  assert.equal(overview.setup.netLayer.value.state, 'FRESH');
  assert.equal(overview.setup.netDeviceState(fresh.devices[0]), '在线', '新鲜时按实况显示');

  // 本地到期 ⇒ 计数与状态必须降级为未知
  overview.setup.netLayer.value = { ...fresh, observed_at: now - 121 };
  assert.equal(overview.setup.netLayerFresh.value, false, '超过 ttl 必须标为不可用');
  assert.equal(overview.setup.netDeviceState(fresh.devices[0]), '未知（观测已过期）');
});

test('network layer load failure never leaves a stale layer marked fresh', async t => {
  const overview = startOverview((url) => url === '/api/network'
    ? Promise.resolve({ ok: false, json: async () => ({}) })
    : Promise.resolve(response({ groups: [], thresholds: [] })));
  t.after(overview.stop);
  await overview.setup.loadNetwork();
  assert.equal(overview.setup.netLayer.value, null);
  assert.equal(overview.setup.netLayerFresh.value, false);
});
