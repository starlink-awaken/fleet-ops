/* Execute the actual app.js tooltip formatter with an offline Vue/ECharts shell. */
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const test = require('node:test');

test('topology tooltip escapes every inventory name and observation string', async () => {
  let mounted, option;
  const attack = `<img src=x onerror="alert(1)">&'`;
  const escaped = '&lt;img src=x onerror=&quot;alert(1)&quot;&gt;&amp;&#39;';
  const node = { id: attack, name: attack, access_name: attack,
    zone: attack, tier: attack, role: attack, status: 'up',
    observation_source: {collector: attack, transport: attack},
    observation_result: attack, peer_rx: 0, peer_tx: 0 };
  const chart = { setOption(value) { option = value; } };
  const context = {
    Vue: {
      createApp(opts) { opts.setup(); return { mount() {} }; },
      reactive: value => value, ref: value => ({value}),
      computed: getter => ({ get value() { return getter(); } }),
      nextTick: async () => {}, watch() {}, onMounted(fn) { mounted = fn; }, onBeforeUnmount() {},
    },
    WebSocket: class { constructor() {} }, location: {protocol: 'http:', host: 'offline'},
    fetch: async url => ({json: async () => url === '/api/topology' ? {nodes: [node], links: []} : {}}),
    echarts: {init: () => chart}, document: {getElementById: () => ({})},
    window: {addEventListener() {}}, setInterval() {}, clearInterval() {}, setTimeout() {}, clearTimeout() {},
    AbortController: class { constructor() { this.signal = {}; } abort() {} },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../hawkui/web/app.js'), 'utf8'), context);
  await mounted();
  await new Promise(setImmediate);
  assert.ok(option, 'actual renderTopo must create chart options');
  const html = option.tooltip.formatter({dataType: 'node', data: {meta: node}});
  // Track-A MEDIUM 整改: 原实现同时用「计数=9」与「startsWith」两处断言检查同一 transedia 串,
  // 且硬编码字段数量(9)会随字段增减而脆弱失败。改为语义断言:
  //   ① 不得产生 HTML 元素; ② 不得出现原始攻击串; ③ 必须以转义形式出现; ④ 可信标签仍工作。
  assert.ok(!html.includes('<img'), 'untrusted names must not create HTML elements');
  assert.ok(!html.includes(attack), 'no raw attack string in tooltip');
  assert.ok(html.includes(escaped), 'untrusted values must appear in escaped form');
  assert.ok(html.startsWith(`<b>${escaped}</b>`), 'trusted tooltip markup remains functional');
  assert.ok(html.includes(`<b>${escaped}</b>`), 'escaped value must still be wrapped by trusted markup');
  assert.equal(option.tooltip.formatter({dataType: 'edge'}), '');
});
