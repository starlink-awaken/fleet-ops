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
      if (url !== '/api/service-health') return Promise.resolve(response({}));
      requests.push(options);
      return serviceFetch(options);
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
    setup, requests, intervals,
    poll() { return [...intervals.values()].find(({ delay }) => delay === 30000); },
    centerPoll() { return [...intervals.values()].find(({ callback }) => callback.toString().includes('loadCenter')); },
    async tab(name) { setup.tab.value = name; await vue.nextTick(); },
    stop() { unmounts.splice(0).forEach(callback => callback()); scope.stop(); },
  };
}

const response = data => ({ ok: true, json: async () => data });
const settle = () => new Promise(resolve => setImmediate(resolve));

test('Overview polls immediately, avoids concurrent requests, and refreshes on return', async t => {
  let finish;
  const overview = startOverview(() => new Promise(resolve => { finish = resolve; }));
  t.after(overview.stop);

  assert.equal(overview.requests.length, 1);
  overview.poll().callback();
  assert.equal(overview.requests.length, 1);

  finish(response({ state: 'FRESH', age_seconds: 42, endpoints: {
    'infra-net-01-coredns': { status: 'DEGRADED', checks: { udp: 'PASS', tcp: 'TIMEOUT' } },
  } }));
  await settle();
  assert.equal(overview.setup.serviceHealth.value.state, 'FRESH');
  assert.equal(overview.setup.serviceHealth.value.age_seconds, 42);
  assert.equal(overview.setup.serviceHealth.value.endpoints['infra-net-01-coredns'].checks.tcp, 'TIMEOUT');

  await overview.tab('admin');
  assert.ok(overview.centerPoll());
  assert.equal(overview.requests.length, 1);

  await overview.tab('overview');
  assert.equal(overview.requests.length, 2);
  const signal = overview.requests[1].signal;
  overview.stop();
  assert.ok(overview.poll());
  assert.equal(signal.aborted, true);
  finish(response({ state: 'DISABLED' }));
  await settle();
  assert.equal(overview.setup.serviceHealth.value.state, 'FRESH');
});

test('Overview preserves stale and disabled states and recovers from failed fetches', async t => {
  const outcomes = [
    () => response({ state: 'STALE', age_seconds: 360 }),
    () => ({ ok: false, json: async () => ({ state: 'FRESH' }) }),
    () => { throw new Error('disconnected'); },
    () => ({ ok: true, json: async () => { throw new SyntaxError('bad JSON'); } }),
    () => response({ state: 'DISABLED' }),
  ];
  const overview = startOverview(async () => outcomes.shift()());
  t.after(overview.stop);

  await settle();
  assert.equal(overview.setup.serviceHealth.value.state, 'STALE');
  for (const expected of ['UNAVAILABLE', 'UNAVAILABLE', 'UNAVAILABLE', 'DISABLED']) {
    overview.poll().callback();
    await settle();
    assert.equal(overview.setup.serviceHealth.value.state, expected);
  }
});
