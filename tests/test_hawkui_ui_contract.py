"""HawkUI 前端结构与设计令牌的静态合同。

防的是三类回归：
  1. 结构锚点丢失（前端大改后某个区块找不到了）
  2. 颜色语义混用（状态色被拿去表达分组维度）
  3. 字号/色值回退到旧体系（10.5px 小字、遗留色板）
"""
import ast
import json
import math
import re
import tomllib
import time
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

from hawkui import thresholds

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / 'hawkui' / 'web'
THRESHOLDS = ROOT / 'config' / 'thresholds.toml'


def html():
    return (WEB / 'index.html').read_text()


def css():
    return (WEB / 'style.css').read_text()


def frontend_threshold_op(script):
    """从 app.js 里解析出阈值过滤器**实际使用**的 op。

    既认内联字面量(r.op === "..."), 也认具名常量(r.op === THRESHOLD_OP ⇒ 追到
    它的绑定值) —— 前者防"改回内联写死", 后者防"常量忘了跟后端同步"。
    """
    match = re.search(r'\.op\s*===\s*(?:"([^"]*)"|([A-Za-z_$][\w$]*))', script)
    if not match:
        return None
    literal, name = match.groups()
    if literal is not None:
        return literal
    bound = re.search(r'(?<![.\w$])' + re.escape(name) + r'\s*=\s*"([^"]*)"', script)
    return bound.group(1) if bound else None


class UiContract(unittest.TestCase):
    def test_required_anchors_exist(self):
        text = html()
        for anchor in ('data-host-id', 'data-node-type', 'id="fleetTrend"',
                       'id="obsDrawer"', 'id="topoChart"', 'id="hostDetail"'):
            self.assertIn(anchor, text, f'缺少结构锚点 {anchor}')

    def test_naming_contract_strings_preserved(self):
        text = html()
        for needle in (':value="h.id">{{ hostLabel(h) }}', '{{ hostLabel(detail) }}',
                       '{{ hostLabel(h) }}', 'ID {{ h.id }}'):
            self.assertIn(needle, text, f'既有命名契约字符串丢失: {needle}')

    def test_css_defines_token_scale(self):
        text = css()
        for token in ('--bg:', '--surface:', '--ink:', '--ok:', '--warn:', '--crit:', '--idle:'):
            self.assertIn(token, text, f'缺少设计令牌 {token}')

    def test_dimension_colors_do_not_reuse_status_colors(self):
        text = css()
        # 维度色（zone / 图表系列）不得引用状态色变量
        self.assertNotRegex(text, r'--(?:zone|series)[a-z-]*:\s*var\(--(?:ok|warn|crit|idle)\)')
        # 正常态机器卡不得硬编码维度色
        self.assertNotRegex(text, r'\.hostcard\.up[^{]*\{[^}]*#(?:2dd4bf|38bdf8|a78bfa)')

    def test_font_size_floor(self):
        text = css()
        for size in re.findall(r'font-size:\s*(\d+)px', text):
            self.assertGreaterEqual(int(size), 11, f'字号 {size}px 低于 11px 下限')
        # 徽章/胶囊/标签不得低于 12px
        for match in re.finditer(r'\.(?:badge|chip|pill|label)[^{]*\{[^}]*?font-size:\s*(\d+)px', text, re.S):
            self.assertGreaterEqual(int(match.group(1)), 12,
                                    f'徽章类字号 {match.group(1)}px 低于 12px 下限')

    def test_no_hardcoded_legacy_palette(self):
        text = css()
        for legacy in ('#0b1220', '#111a2c', '#1a2438', '#24304a', '#e2e8f0', '#8ea0bb'):
            self.assertNotIn(legacy, text, f'遗留色值 {legacy} 未迁移到令牌')

    def test_down_host_is_not_visually_demoted(self):
        text = css()
        match = re.search(r'\.hostcard\.down[^{]*\{[^}]*\}', text)
        self.assertIsNotNone(match, '缺少 .hostcard.down 状态样式')
        self.assertNotIn('opacity', match.group(0), '故障机器不得被 opacity 弱化')

    def test_observation_detail_fields_are_preserved(self):
        """观测链路的字段一个都不能丢（新鲜度/来源/结果/失败原因）。"""
        text = html()
        for needle in ('gateway_checks', 'CONFIG_BACKUP_HOSTS', 'SHADOW_PAIR_STATES',
                       'UNIT_SERVICE_NAMES', 'listenerNodes', 'shadowHosts',
                       'unitServiceHealth', 'serviceIncidents', 'roleHealth'):
            self.assertIn(needle, text, f'观测明细字段丢失: {needle}')

    def test_observation_semantics_tokens_present(self):
        """来源/结果/沿用/失败原因必须在模板里有落点。

        模板侧：必须绑定承载语义的 helper（来源/结果）与原始字段（沿用/失败原因）。
        逻辑侧：app.js 必须真的读取 observation_source / observation_result，
        否则 helper 渲染出来的是空值 —— 语义就等于丢了。
        """
        text = html()
        for needle in ('observationSourceText', 'observationResultText',
                       'carried_forward', 'reason'):
            self.assertIn(needle, text, f'模板缺少观测语义落点: {needle}')
        script = (WEB / 'app.js').read_text()
        for needle in ('observation_source', 'observation_result'):
            self.assertIn(needle, script, f'app.js 未读取观测字段: {needle}')

    def test_hawkui_center_rejects_zero_healthy_state_for_unknown_provider(self):
        script = (WEB / "app.js").read_text()
        text = html()
        self.assertIn('dataState: "UNKNOWN"', script)
        self.assertIn('cRes.data?.firing_details?.state === "KNOWN" && Array.isArray(cRes.data?.firing_details?.items)', script)
        self.assertIn('centerHealth.value = validatedDeps', script)
        self.assertIn('if (tab.value === "center") loadCenter()', script)
        self.assertIn('productEntriesStale = computed(() => (Number.isFinite(center.value.productEntriesReceivedAt)', script)
        self.assertIn('host.carried_forward = carriedForward', script)
        self.assertIn("center.dataState !== 'KNOWN' || !center.prometheus", text)
        self.assertIn("center.lastSuccessfulCenterTs ? centerAge : '无成功记录'", text)
        self.assertNotIn("fmtAge(centerAge)", text)
        self.assertIn("guardUnknownCount ? 'unknown'", text)
        self.assertIn("角色：导航门户（注册）", text)
        self.assertIn("项目治理（独立域）", text)
        self.assertIn("Monitoring &amp; logs", text)
        self.assertIn("采集数据过期 · 当前未知", text)
        self.assertIn("center.productEntriesState === 'ERROR'", text)
        self.assertIn("firingDetailUnavailable", text)

    def test_product_entry_staleness_keeps_navigation_links_visible(self):
        script = (WEB / "app.js").read_text()
        text = html()
        self.assertIn("if (!Array.isArray(entries)) return null", script)
        self.assertNotIn("if (!Array.isArray(entries) || productEntriesStale.value) return null", script)
        self.assertIn("入口观测已过期；以下链接保留仅作导航", text)
        self.assertIn("if (productEntriesStale.value) return \"观测过期 · 仅作历史参考\";", script)
        self.assertIn("entryProbeNote", text)

    def test_stale_snapshot_never_presents_last_known_alert_counts_as_current(self):
        text = html()
        script = (WEB / "app.js").read_text()
        self.assertIn("v-if=\"attentionUnknown\" class=\"attention\"", text)
        self.assertIn("stale ? '采集数据过期 · 当前未知' : '采集新鲜度'", text)
        self.assertIn('const REACHABLE_STATUSES = new Set(["up", "warn", "crit", "relay_unreachable"])', script)
        self.assertIn("liveReachableCount", text)
        self.assertIn("liveUpCount", text)
        self.assertNotIn('lastKnownUpCount', script)
        self.assertIn('dataState.value === "KNOWN" && !stale.value && v.status === "firing"', script)
        self.assertIn('current_state: "UNKNOWN"', script)
        self.assertIn('firingDetailUnavailable', script)
        self.assertIn('cRes.data?.firing_details?.state === "KNOWN"', script)
        self.assertIn("overviewSnapshotUnknown ? '待处置数未知' : firingAlerts.length + ' 条待处置'", text)
        self.assertIn("overviewSnapshotUnknown ? '命中数未知' : thresholdHitCount + ' 台命中'", text)
        self.assertIn("当前待处理状态未知", text)
        self.assertIn(":class=\"stale ? 'idle' : attention.length ? 'crit' : 'idle'\"", text)
        self.assertIn("v-if=\"transientCount && !attentionUnknown\"", text)
        self.assertIn("stale || attentionUnknown ? '—' : attention.length", text)
        # 故障分层子行必须存在且在未知态不渲染（历史维度一旦被整段删除，KNOWN 态也会丢信息）。
        self.assertIn("瞬时抖动 {{ transientCount }}", text)
        self.assertIn("预期离线 {{ expectedOfflineCount }}", text)
        self.assertIn("按清单不采集 {{ notCollectedCount }}", text)
        self.assertIn("越阈值（未知）", text)
        self.assertIn("分类计数未知 · 最近成功快照仅供历史参考", text)
        self.assertIn("T0 核心节点（未知）", text)
        self.assertIn('status: "unknown"', script)
        self.assertIn("v-if=\"!attentionUnknown\"", text)

    def test_topology_uses_reachable_wording_consistent_with_overview(self):
        """拓扑页与运维中枢只用「可达」—— 指标越线的主机仍是可达, 不叫在线。"""
        text = html()
        script = (WEB / "app.js").read_text()
        self.assertIn("REACHABLE_STATUSES.has(n.status)", script)
        self.assertIn("topoStatusFilter = 'up'\">可达", text)
        self.assertIn("{{ lane.online }} 可达", text)
        self.assertIn("{{ z.online }} 可达", text)
        self.assertIn("全部可达", text)
        self.assertNotIn("在线 <b>", text)
        self.assertIn("expireServiceHealth", script)
        self.assertIn('up: "正常"', script)
        self.assertIn('label: "正常"', script)
        self.assertNotIn("在线 <b>", text)

    def test_topology_shows_degraded_banner_when_read_fails_or_snapshot_unknown(self):
        script = (WEB / "app.js").read_text()
        text = html()
        self.assertIn('v-if="topoStale" class="topo-stale-banner"', text)
        self.assertIn("topoUnavailable.value = true", script)
        self.assertIn("topoObservedAt.value = Date.now() / 1000", script)
        self.assertIn("const topoStale = computed(() => overviewSnapshotUnknown.value", script)

    def test_heartbeat_beam_degrades_to_unknown_pattern_when_snapshot_untrusted(self):
        script = (WEB / "app.js").read_text()
        text = html()
        style = css()
        self.assertIn('if (unknown) tone = "unknown";', script)
        self.assertIn("状态未知（最近一次快照）", script)
        self.assertIn(".pulse-seg.unknown", style)
        self.assertIn("(overviewSnapshotUnknown ? ' · 当前状态未知' : '')", text)

    def test_domain_tablist_has_selection_panels_and_keyboard_navigation(self):
        text = html()
        script = (WEB / "app.js").read_text()
        self.assertIn('aria-label="观察域"', text)
        self.assertIn(':aria-selected="domainKey===d.key"', text)
        self.assertIn('aria-controls="dom-panel"', text)
        self.assertIn(':id="\'dom-tab-\' + d.key"', text)
        self.assertIn("id=\"dom-panel\" role=\"tabpanel\" :aria-labelledby=\"'dom-tab-' + domainKey\"", text)
        self.assertIn("const onDomTabKeydown = (event, currentKey) => {", script)
        self.assertIn('document.getElementById("dom-tab-" + list[targetIndex].key)?.focus();', script)
        # 心跳横梁每格是可点击按钮, 容器不得是 role="img"(否则内部交互元素不可达)。
        self.assertIn('class="fleet-pulse" role="group"', text)
        self.assertNotIn('class="fleet-pulse" role="img"', text)

    def test_clickable_host_cards_are_keyboard_operable_buttons(self):
        text = html()
        self.assertIn(":data-attn-id=\"h.id\" @click=\"openHost(h)\" tabindex=\"0\" role=\"button\"", text)
        self.assertIn(':aria-label="\'打开 \' + hostLabel(h) + \' 详情\'"', text)
        self.assertIn('@keydown.space.prevent="openHost(h)"', text)

    def test_host_detail_modal_traps_focus_and_restores_it(self):
        text = html()
        script = (WEB / "app.js").read_text()
        self.assertIn('id="hostDetail" role="dialog" aria-modal="true" aria-labelledby="hostDetailTitle" tabindex="-1" @keydown="onModalKeydown"', text)
        self.assertIn('let detailReturnFocus = null;', script)
        self.assertIn("(dialog?.querySelector('.modal-nav button[aria-label=\"关闭\"]') || dialog)?.focus();", script)
        self.assertIn('if (target && typeof target.focus === "function" && document.contains(target)) target.focus();', script)
        self.assertIn("const onModalKeydown = event => {", script)
        self.assertIn("if (detail.value) {\n        /* 详情模态打开时只有", script)
        self.assertNotIn("!obsOpen.value && detail.value && (e.key", script)
        self.assertIn('if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }', script)

    def test_domains_projection_carries_and_renders_snapshot_freshness(self):
        text = html()
        script = (WEB / "app.js").read_text()
        self.assertIn('v-if="domainsStale" class="dom-stale-banner"', text)
        self.assertIn("const domainsStale = computed(() => {", script)
        self.assertIn('d.source?.data_state !== "KNOWN" || d.source?.stale', script)
        self.assertIn('if (d.source?.data_state !== "KNOWN" || d.source?.stale) return true;', script)
        self.assertIn("domainsStale ? '—' : currentDomain.summary.crit", text)
        self.assertIn("domainsStale ? '分布已过期，当前状态未知'", text)
        self.assertIn("domainsStale ? 0 : domShare('crit') + '%'", text)
        # 观察域留在页内时必须自己轮询, 且只能有一个定时器。
        self.assertIn("domainsTimer = setInterval(loadDomains, 30000);", script)
        self.assertNotIn('setInterval(() => { if (tab.value === "domains") loadDomains(); }, 60000)', script)

    def test_network_layer_expires_and_gates_facility_counts(self):
        text = html()
        script = (WEB / "app.js").read_text()
        self.assertIn("const expireNetworkLayer = (layer, nowMs) => {", script)
        self.assertIn("const netLayerFresh = computed(() => {", script)
        self.assertIn("if (!netLayerFresh.value) return \"未知（观测已过期）\";", script)
        self.assertIn("netLayerFresh ? netFacilityCount : '—'", text)
        self.assertIn("netLayerFresh ? netUnregisteredCount : '—'", text)
        self.assertIn('v-else-if="netLayer.state === \'STALE\'">观测已过期', text)

    def test_service_health_sample_expires_locally_before_next_poll(self):
        script = (WEB / "app.js").read_text()
        self.assertIn("const expireServiceHealth = (reading, nowMs) => {", script)
        self.assertIn("serviceHealth.value = expireServiceHealth(serviceHealth.value, serviceHealthClock.value);", script)

    def test_main_tablist_exposes_selection_panels_and_mobile_reflow(self):
        text = html()
        script = (WEB / "app.js").read_text()
        style = css()
        self.assertIn('aria-label="HawkUI主视图"', text)
        self.assertIn(':aria-selected="tab===\'overview\'"', text)
        self.assertIn('aria-controls="panel-overview"', text)
        self.assertIn('@keydown="onTabKeydown($event, \'overview\')"', text)
        self.assertIn('role="tabpanel" aria-labelledby="tab-overview"', text)
        self.assertIn('class="tabs-ext-group"', text)
        self.assertIn('const onTabKeydown', script)
        self.assertIn('event.key === "ArrowRight"', script)
        self.assertIn('event.key === "Home"', script)
        # 420px 块必须晚于 900px 块, 否则同特异性下会被 900px 规则整体遮蔽。
        wide = style.index('@media (max-width: 900px)')
        narrow = style.index('@media (max-width: 420px)')
        self.assertGreater(narrow, wide, '420px 媒体查询块必须位于 900px 块之后')
        self.assertIn('document.getElementById("tab-" + tabs[Number(e.key) - 1])?.focus();', script)
        self.assertIn("if (detail.value) {\n        /* 详情模态打开时只有", script)
        self.assertIn('@media (max-width: 420px)', style)

    def test_admin_grid_and_form_controls_shrink_at_mobile_width(self):
        style = css()
        admin_breakpoint = re.search(
            r'@media \(max-width: 1180px\)\s*\{\s*\.admin\s*\{([^}]*)\}', style)
        self.assertIsNotNone(admin_breakpoint)
        self.assertIn('grid-template-columns: minmax(0, 1fr)', admin_breakpoint.group(1))
        self.assertRegex(style, r'\.admin-card\s*\{[^}]*min-width:\s*0;')
        narrow = style.split('@media (max-width: 420px)', 1)[1].split('@media', 1)[0]
        self.assertRegex(narrow, r'\.form-row\s*\{[^}]*flex-wrap:\s*wrap;')
        self.assertRegex(narrow, r'\.form-row select, \.form-row input\s*\{[^}]*min-width:\s*0;')

    def test_expected_offline_is_projected_from_inventory(self):
        """清单声明 expected_offline 的主机 ⇒ 快照带该标记(离线属预期, 不是故障)。"""
        tree = ast.parse((ROOT / 'hawkui' / 'server.py').read_text())
        funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef)
                 and n.name in ('build_snapshot', 'reach_confirm', 'fault_layer', 'ssh_provisioned')]
        self.assertTrue(funcs, 'build_snapshot 缺失')
        state = {'ts': time.time(), 'hosts': {'nas-id': {'state': 'up'}, 'up-id': {'state': 'up'}}}
        env = dict(time=time, json=json, math=math, tomllib=tomllib)
        env.update({
            'INVENTORY': {
                'nas-id': {'access_name': 'home-nas-01', 'display_name': '家庭 NAS', 'expected_offline': True},
                'up-id': {'access_name': 'unit-hv-01', 'display_name': '单位宿主'},
            },
            'NODE_TYPE_LABELS': {}, 'NODE_TYPES_BY_HOST': {},
            'read_state': lambda: state,
            '_cache': {'state_error': None},
            'resolve_ssh_alias': lambda hid: '',
            'read_fleet_alerts': lambda: {},
            'evaluate_thresholds': lambda: [],
            'CONFIG': {'thresholds': []},
            'project_host': lambda hid, h, st, now: {'state': 'up', 'status': 'up'},
            'passive_snapshot_coverage': lambda *_: {},
            'state_age': lambda st, now: 1.0,
            'valid_epoch': lambda ts, now: True,
            'is_stale': lambda st, now: False,
            'FLEET_THRESHOLDS_PATH': ROOT / 'no-such-thresholds.toml',
        })
        exec(compile(ast.Module(body=funcs, type_ignores=[]), 'hawkui/server.py', 'exec'), env)
        snapshot = env['build_snapshot']()
        self.assertTrue(snapshot['hosts']['nas-id']['expected_offline'])
        self.assertFalse(snapshot['hosts']['up-id']['expected_offline'])

    def test_expected_offline_is_separated_from_real_faults(self):
        """预期离线必须与真实故障分开呈现(治理约束:计划关机与真实故障分别呈现)。"""
        text = html()
        self.assertIn('expected-offline', text, '模板缺少预期离线卡片样式类')
        self.assertIn('statusText(h)', text, '模板未按主机维度取状态文案')
        script = (WEB / 'app.js').read_text()
        for needle in ('isExpectedOffline', 'expected_offline', 'realDownCount'):
            self.assertIn(needle, script, f'app.js 缺少预期离线判别: {needle}')

    # ── 故障分层: 预期离线 / 瞬时抖动 / 持续故障 ──────────────────────────

    def _fault_layer_func(self):
        tree = ast.parse((ROOT / 'hawkui' / 'server.py').read_text())
        funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'fault_layer']
        self.assertTrue(funcs, 'fault_layer 缺失')
        env = dict(tomllib=tomllib)
        exec(compile(ast.Module(body=funcs, type_ignores=[]), 'hawkui/server.py', 'exec'), env)
        return env['fault_layer']

    def test_fault_layer_separates_transient_from_sustained(self):
        """单轮失败只是抖动; 连续失败达 confirm 才是故障; 预期离线不是故障。"""
        fault_layer = self._fault_layer_func()
        cases = (
            # (host, expected_offline, ssh_entry, confirm, 期望层)
            ({'status': 'down', 'fails': 1}, False, True, 2, 'transient'),
            ({'status': 'timeout', 'fails': 0}, False, True, 2, 'transient'),
            ({'status': 'noaccess', 'fails': 1}, False, True, 2, 'transient'),
            ({'status': 'down', 'fails': 2}, False, True, 2, 'fault'),
            ({'status': 'timeout', 'fails': 7}, False, True, 2, 'fault'),
            ({'status': 'noaccess', 'fails': 88}, False, True, 2, 'fault'),
            ({'status': 'down', 'fails': 5925}, True, True, 2, 'expected'),
            ({'status': 'crit'}, False, True, 2, 'fault'),
            ({'status': 'warn'}, False, True, 2, 'fault'),
            ({'status': 'up'}, False, True, 2, 'ok'),
            ({'status': 'skipped'}, False, True, 2, 'ok'),
        )
        for host, expected_offline, ssh_entry, confirm, expected in cases:
            with self.subTest(host=host, expected_offline=expected_offline):
                self.assertEqual(
                    fault_layer(host, expected_offline, ssh_entry, confirm), expected)

    def test_fault_layer_tolerates_missing_fails(self):
        """老采集器不写 fails 时按 0 处理(证据不足 ⇒ 判为抖动, 不误报故障)。"""
        fault_layer = self._fault_layer_func()
        self.assertEqual(fault_layer({'status': 'down'}, False, True, 2), 'transient')
        self.assertEqual(fault_layer({'status': 'down', 'fails': 'x'}, False, True, 2), 'transient')

    def test_fault_layer_marks_sshless_hosts_as_not_collected(self):
        """清单未声明 SSH 入口 ⇒ 不可达不是机器故障, 而是"按契约不采集"。"""
        fault_layer = self._fault_layer_func()
        self.assertEqual(
            fault_layer({'status': 'noaccess', 'fails': 89}, False, False, 2), 'not_collected')
        self.assertEqual(
            fault_layer({'status': 'down', 'fails': 5926}, False, False, 2), 'not_collected')
        # 预期离线优先于"不采集"(nas 两项都成立时按预期离线呈现)
        self.assertEqual(
            fault_layer({'status': 'down', 'fails': 5926}, True, False, 2), 'expected')
        # 机器在线(采到了样本)时不因缺 SSH 入口而降级
        self.assertEqual(fault_layer({'status': 'up'}, False, False, 2), 'ok')

    def test_reach_confirm_matches_fleet_alert_threshold(self):
        """分层口径必须与告警引擎一致: 都取 config/thresholds.toml [reach].confirm。"""
        tree = ast.parse((ROOT / 'hawkui' / 'server.py').read_text())
        funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'reach_confirm']
        self.assertTrue(funcs, 'reach_confirm 缺失')
        env = dict(tomllib=tomllib, FLEET_THRESHOLDS_PATH=ROOT / 'config' / 'thresholds.toml')
        exec(compile(ast.Module(body=funcs, type_ignores=[]), 'hawkui/server.py', 'exec'), env)
        confirm = env['reach_confirm']()
        fleet = tomllib.loads((ROOT / 'config' / 'thresholds.toml').read_text())
        self.assertEqual(confirm, fleet['reach']['confirm'])

    def test_frontend_consumes_fault_layer_without_second_guess(self):
        """前端必须消费服务端给出的分层, 不得自己再推断一套。"""
        script = (WEB / 'app.js').read_text()
        for needle in ('fault_layer', 'isTransient', 'isFault', 'transientCount', 'faultCount',
                       'isNotCollected'):
            self.assertIn(needle, script, f'app.js 缺少故障分层消费: {needle}')
        text = html()
        self.assertIn('transient', text, '模板缺少瞬时抖动卡片样式类')
        self.assertIn('瞬时抖动', text, '模板缺少瞬时抖动文案')
        self.assertIn('faultStatusCounts', script, '脚本缺少持续故障分层统计')
        # 徽章必须按主机对象取色, 传字符串会让色调恒为 idle
        self.assertNotIn('statusPill(h.status)', text, 'statusPill 被当作字符串调用')

    def test_transient_hosts_excluded_from_attention(self):
        """瞬时抖动不进关注区(否则一次偶发超时就会占掉首屏)。"""
        script = (WEB / 'app.js').read_text()
        self.assertIn('!isTransient(h)', script, '关注区未排除瞬时抖动')
        css_text = css()
        self.assertIn('.hostcard.transient', css_text, '缺少瞬时抖动卡片样式')

    def test_alerts_of_expected_offline_hosts_are_not_faults(self):
        """预期离线 / 按清单不采集的机器: reach 告警归入"不作为故障", 不占严重/警告位。"""
        script = (WEB / 'app.js').read_text()
        self.assertIn('alertLayerNote', script, 'app.js 未给告警加分层注解')
        self.assertIn('不作为故障', script, 'app.js 缺少"不作为故障"分组')
        text = html()
        self.assertIn('alert-row-note', text, '模板缺少告警注解落点')
        css_text = css()
        self.assertIn('.alert-group.muted', css_text, '缺少"不作为故障"分组样式')

    # ── 阈值算子口径: 前端过滤器必须与后端 flatten() 同源 ──────────────────

    def test_frontend_threshold_op_matches_backend_flatten(self):
        """前端阈值过滤器的 op 必须与后端 flatten() **实际产出**的 op 一致。

        后端 op 从 flatten() 的输出推导(测试里不写死字符串); 前端若用错 op ⇒
        那个过滤器恒空 ⇒ 阈值刻度线/越线说明/余量读数**静默**消失 ——
        仓里没有任何其它测试能发现这件事, 这条守卫就是那道网。
        """
        ops = {r['op'] for r in thresholds.flatten(thresholds.parse(THRESHOLDS.read_text()))}
        self.assertEqual(len(ops), 1, 'flatten() 的 op 必须唯一')
        backend_op = ops.pop()
        script = (WEB / 'app.js').read_text()
        frontend_op = frontend_threshold_op(script)
        self.assertIsNotNone(frontend_op, 'app.js 找不到阈值过滤器的 op 比较')
        self.assertEqual(frontend_op, backend_op,
                         f'前端 op={frontend_op!r} 与后端 flatten() 的 {backend_op!r} 失配')
        # app.js 必须带着后端实际产出的那个 op 字面量(它是前端的唯一口径出处)
        self.assertIn(f'"{backend_op}"', script, 'app.js 未包含后端实际产出的 op 字面量')
        # op 比较里不得再出现别的字面量(旧口径残留 ⇒ 前端过滤器会静默失配)
        for used in re.findall(r'\.op\s*===\s*"([^"]*)"', script):
            self.assertEqual(used, backend_op, f'app.js 仍用非后端口径的字面量 {used!r}')
        # 已作废的旧 op 不得再出现在 op 比较里(HTML 转义表里的 ">" 不算)
        self.assertNotRegex(script, r'\.op\s*===\s*">"')


if __name__ == '__main__':
    unittest.main()
