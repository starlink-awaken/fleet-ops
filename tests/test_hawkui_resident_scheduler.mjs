import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { createContext, runInContext } from 'node:vm';

const read = path => readFileSync(new URL(`../hawkui/web/${path}`, import.meta.url), 'utf8');
const nowMs = Date.UTC(2026, 11, 5, 3);
const nowSeconds = nowMs / 1000;

function reading(overrides = {}) {
  return {
    schema: 'work-agent.task-hub-readiness/v1',
    source: 'control-01',
    status: 'observed',
    observed_at: nowSeconds,
    resident_queue: 'NOT_INITIALIZED',
    resident_dispatcher: 'NOT_OBSERVED',
    agent_ticks: 'FRESH',
    last_tick: { sample_at: nowSeconds, agents: 6, ok: 6, failed: 0 },
    ...overrides,
  };
}

function mountTaskHub() {
  let now = nowMs;
  const scheduled = new Map();
  const context = createContext({
    Date: class extends Date { static now() { return now; } },
    setTimeout(callback, delay) {
      const token = Symbol();
      scheduled.set(token, { callback, due: now + delay });
      return token;
    },
    clearTimeout(token) { scheduled.delete(token); },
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
    get readiness() { return setup.taskHub.value.readiness; },
    async push(value) {
      setup.hosts.value = [{ id: 'control-01', task_hub_readiness: value }];
      await vue.nextTick();
    },
    async advanceTo(target) {
      for (let iteration = 0; iteration < 10; iteration++) {
        const next = [...scheduled].sort(([, a], [, b]) => a.due - b.due)[0];
        if (!next || next[1].due > target) {
          now = target;
          return;
        }
        const [token, timer] = next;
        scheduled.delete(token);
        now = timer.due;
        timer.callback();
        await vue.nextTick();
      }
      assert.fail('repeated timers failed to settle');
    },
    stop() { scope.stop(); },
  };
}

test('fresh task readiness shows overdue Resident duration independently of dispatcher', async t => {
  const hub = mountTaskHub();
  t.after(hub.stop);
  await hub.push(reading({ resident_scheduler: { state: 'OVERDUE', elapsed_seconds: 19680 } }));
  assert.equal(hub.readiness.scheduler?.label, 'Resident 作业超时');
  assert.equal(hub.readiness.scheduler.duration, '5 小时 28 分钟');
  assert.equal(hub.readiness.scheduler.overdue, true);
  assert.equal(hub.readiness.dispatcher, '未观测到');
  assert.equal(hub.readiness.heartbeat, '心跳 6/6 正常');
});

test('Resident row has independent warning and duration bindings in the template', () => {
  const index = read('index.html');
  assert.match(index, /v-if="taskHub\.readiness\.scheduler"/);
  assert.match(index, /taskHub\.readiness\.scheduler\.overdue/);
  assert.match(index, /\{\{ taskHub\.readiness\.scheduler\.label \}\}/);
  assert.match(index, /\{\{ taskHub\.readiness\.scheduler\.duration \}\}/);
});

test('Resident status hides at the readiness deadline without a new sample', async t => {
  const hub = mountTaskHub();
  t.after(hub.stop);
  await hub.push(reading({ resident_scheduler: { state: 'OVERDUE', elapsed_seconds: 661 } }));
  const deadline = nowMs + 11 * 60_000;
  await hub.advanceTo(deadline - 1);
  assert.equal(hub.readiness.scheduler?.label, 'Resident 作业超时');
  await hub.advanceTo(deadline);
  assert.equal(hub.readiness.label, '样本已过期');
  assert.equal(hub.readiness.scheduler, undefined);
});

test('old and malformed optional fields preserve readiness without a Resident label', async t => {
  const hub = mountTaskHub();
  t.after(hub.stop);
  for (const overrides of [
    {},
    { resident_scheduler: [] },
    { resident_scheduler: null },
    { resident_scheduler: { state: 'OVERDUE', elapsed_seconds: null } },
    { resident_scheduler: { state: 'RUNNING', elapsed_seconds: -1 } },
    { resident_scheduler: { state: 'RUNNING', elapsed_seconds: 12.5 } },
    { resident_scheduler: { state: 'RUNNING', elapsed_seconds: '11' } },
    { resident_scheduler: { state: 'IDLE', elapsed_seconds: 0 } },
    { resident_scheduler: { state: 'UNVERIFIED' } },
    { resident_scheduler: { state: 'UNKNOWN', elapsed_seconds: null } },
  ]) {
    await hub.push(reading(overrides));
    assert.equal(hub.readiness.scheduler, undefined, JSON.stringify(overrides));
    assert.equal(hub.readiness.heartbeat, '心跳 6/6 正常');
    assert.equal(hub.readiness.dispatcher, '未观测到');
  }
});

test('valid running, idle and unverified states have distinct labels', async t => {
  const hub = mountTaskHub();
  t.after(hub.stop);
  for (const [state, elapsedSeconds, label, duration] of [
    ['RUNNING', 42, 'Resident 作业运行中', '42 秒'],
    ['IDLE', null, 'Resident 作业空闲', null],
    ['UNVERIFIED', null, 'Resident 作业待核实', null],
  ]) {
    await hub.push(reading({ resident_scheduler: { state, elapsed_seconds: elapsedSeconds } }));
    assert.equal(hub.readiness.scheduler?.label, label);
    assert.equal(hub.readiness.scheduler.duration, duration);
    assert.equal(hub.readiness.scheduler.overdue, false);
  }
});

test('Resident freshness uses observation time, even when the independent heartbeat expires first', async t => {
  const hub = mountTaskHub();
  t.after(hub.stop);
  await hub.push(reading({
    last_tick: { sample_at: nowSeconds - 60, agents: 6, ok: 6, failed: 0 },
    resident_scheduler: { state: 'OVERDUE', elapsed_seconds: 661 },
  }));
  await hub.advanceTo(nowMs + 10 * 60_000);
  assert.equal(hub.readiness.heartbeat, '心跳样本已过期');
  assert.equal(hub.readiness.scheduler?.label, 'Resident 作业超时');
  await hub.advanceTo(nowMs + 11 * 60_000);
  assert.equal(hub.readiness.label, '样本已过期');
  assert.equal(hub.readiness.scheduler, undefined);
});
