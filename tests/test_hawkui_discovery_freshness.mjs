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
    get liveUpRatio() { return context.__mountedSetup.freshnessAdjustedUp.value; },
    get liveUpCount() { return context.__mountedSetup.liveUpCount.value; },
    get liveHostCount() { return context.__mountedSetup.liveHostCount.value; },
    get liveSampledCount() { return context.__mountedSetup.liveSampledHosts.value.length; },
    projectAge(host) { return context.__mountedSetup.projectedObservationAge(host); },
    get fleetSnapshotAt() { return context.__mountedSetup.fleetSnapshotAt?.value ?? null; },
    get stale() { return context.__mountedSetup.stale.value; },
    get dataState() { return context.__mountedSetup.dataState.value; },
    get receiptAt() { return context.__mountedSetup.hosts.value[0]?.snapshot_received_at; },
    get carriedForward() { return context.__mountedSetup.hosts.value.find(host => host.id === "infra-ops-02")?.carried_forward; },
    get alertCount() { return context.__mountedSetup.customAlerts.value.length; },
    isFresh(snapshotAt, snapshotAge, samples, now, ttl) { return context.__mountedSetup.isFleetSnapshotFresh(snapshotAt, snapshotAge, samples, now, ttl); },
    get freshnessTick() { return [...intervals.values()].find(({ delay }) => delay === 1000); },
    setFleet(value) {
      const snapshotAge = (now - value.ts * 1000) / 1000;
      const hosts = Object.fromEntries(Object.entries(context.__mountedSetup.hosts.value).map(([id, host]) => [id, {...host, snapshot_age_s: snapshotAge, snapshot_received_at: now}]));
      context.__wsInstances.at(-1).emit({type: "snapshot", hosts, ts: value.ts, age_s: snapshotAge, stale_after_s: 900});
      return vue.nextTick();
    },
    pushMalformedState() {
      const hosts = {
        "infra-ops-01": {id: "infra-ops-01", state: "up", status: "crit", breaches: {cpu_used_pct: "crit"}, observation_age_s: 0, collection_state: "collected", collected: true},
        "infra-ops-02": {id: "infra-ops-02", state: "down", status: "down", carried_forward: true, observation_age_s: 60, collection_state: "collected", collected: true},
      };
      const alerts = [{host: "infra-ops-01", metric: "cpu_used_pct", severity: "crit"}];
      context.__latestWebSocket.onmessage({data: JSON.stringify({type: "snapshot", ts: now / 1000, age_s: 0, stale_after_s: 900, collection_scope: "partial", selected_host_ids: ["infra-ops-01"], data_state: "UNKNOWN", state_error: "invalid_snapshot", hosts, custom_alerts: alerts, fleet_alerts: {cpu: {state: "firing"}}, thresholds: [], collector: "test"})});
      return vue.nextTick();
    },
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
  const previousAlerts = discovery.alertCount;
  await discovery.pushMalformedState({dataState: "KNOWN", ts: base / 1000});
  assert.equal(discovery.stale, false);
  assert.equal(discovery.alertCount, previousAlerts + 1);
  await discovery.advanceTo(base + 15 * minute + 1);
  assert.equal(discovery.stale, true);
  assert.equal(discovery.liveUpRatio, null);
  assert.equal(discovery.liveUpCount, null);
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
