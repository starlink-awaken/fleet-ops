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
  const context = createContext({
    Date: class extends Date { static now() { return now; } },
    setTimeout(callback, delay) {
      const token = Symbol();
      timers.set(token, { callback, due: now + delay });
      return token;
    },
    clearTimeout(token) { timers.delete(token); },
  });
  const vue = runInContext(`${read('vendor/vue.global.prod.js')}\nVue`, context);
  const scope = vue.effectScope();
  let setup;
  context.Vue = {
    ...vue,
    createApp: component => ({ mount: () => { setup = scope.run(component.setup); } }),
    onMounted() {},
    onBeforeUnmount() {},
  };
  runInContext(read('app.js'), context);
  return {
    get view() { return setup.deviceDiscovery.value; },
    push(value) {
      setup.hosts.value = [{ id: 'infra-ops-01', tailnet_device_discovery: value }];
      return vue.nextTick();
    },
    async advanceTo(target) {
      for (let iteration = 0; iteration < 20; iteration++) {
        const next = [...timers].sort(([, a], [, b]) => a.due - b.due)[0];
        if (!next || next[1].due > target) {
          now = target;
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
