"""统一访问名合同：稳定资产身份、兼容入口与独立 MagicDNS 漂移读数。"""
import copy
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import collect
import drift_check
import inventory_gen
from fleetlib import load_inventory, validate

MAPPING = {
    'control-01': 'home-mac-01', 'nas': 'home-nas-01',
    'studio-01': 'unit-mac-01', 'infer-01': 'mobile-mac-01',
    'mbp-5-rex': 'mobile-mac-02',
    'embp2014': 'home-mac-02', 'y7000p': 'home-pc-01',
    'lab-gw-01': 'unit-node-05', 'infra-ops-01': 'unit-ops-01',
    'genesis-obs-01': 'unit-ops-02',   # 2026-12-16: Genesis 观测主实例（Creator e2271 语义核准）
    '285h-01': 'unit-hv-01', '285h-02': 'unit-hv-04', '285h-03': 'unit-hv-03',
    'exec-host-01': 'unit-hv-02', 'vm-code-01': 'unit-vm-01',
    'vm-browser-01': 'unit-vm-02', 'unit-studio-01': 'unit-mac-02',
    'compute-i9-01': 'unit-node-04', 'infra-net-01': 'unit-net-01',
    'unit-node-03': 'unit-node-03',   # 2026-12-10: X99 PVE 纳管（status=proposed, reach=lan）
    'unit-nas-01': 'unit-nas-01',
    # 2026-12-21: fleet-svc-a/b = 285H-01/03 的 LXC 101（注册表 genesis-blackbox /
    # doc-backup 的宿主，详见 INCIDENT §5.9 十七）
    'fleet-svc-a': 'unit-node-06', 'fleet-svc-b': 'unit-node-07',
    'unit-mac-03': 'unit-mac-03',
    'unit-mac-04': 'unit-mac-04',
    **{f'bot-{n:02}': f'unit-bot-{n:02}' for n in range(1, 9)},
    **dict(zip(('tencent-sv', 'hk-vm', 'tencent-sh', 'bj-aly', 'aly', 'bd-bj',
                'bwg2', 'bwg3'),
               (f'cloud-vps-{n:02}' for n in range(1, 9)))),  # 2026-12-03: tencent-light-01/cloud-vps-09 随退役移除
}


def host(**kw):
    out = dict(id='old-id', access_name='unit-node-01', display_name='单位节点 01',
               aliases=['legacy'], role='worker', tier='T2', zone='lab', os='linux',
               status='active', reach='lan', lan_ip='192.168.77.9', ssh_user='root')
    out.update(kw)
    return out


class NamingValidation(unittest.TestCase):
    def test_every_existing_host_has_unique_planned_name(self):
        hosts = load_inventory()
        self.assertEqual({h['id']: h.get('access_name') for h in hosts}, MAPPING)
        self.assertEqual(len({h.get('access_name') for h in hosts}), len(hosts))
        self.assertTrue(all(h.get('display_name', '').strip() for h in hosts))

    def test_required_access_name_is_not_implicitly_id(self):
        h = host()
        del h['access_name']
        self.assertTrue(any('access_name' in e for e in validate([h])))

    def test_invalid_access_names_are_rejected(self):
        for name in ('Unit-node-01', 'unknown', 'unit-invalidName-01', 'unit-node-00',
                     'unit-node-1', 'office-node-01', 'unit-node-001', None, 123):
            with self.subTest(name=name):
                self.assertTrue(any('access_name' in e for e in validate([host(access_name=name)])))

    def test_display_name_required_and_menu_control_chars_rejected(self):
        for label in ('', '   ', None, 'bad|bash=evil', 'line\nbreak'):
            with self.subTest(label=label):
                self.assertTrue(any('display_name' in e for e in validate([host(display_name=label)])))

    def test_network_kinds_follow_the_same_published_vocabulary(self):
        for kind in ('net', 'router', 'switch', 'ap', 'cpe', 'mifi'):
            with self.subTest(kind=kind):
                self.assertEqual(validate([host(access_name=f'unit-{kind}-01')]), [])
        self.assertTrue(any('access_name' in e for e in validate([host(access_name='unit-sw-01')])))

    def test_phone_kind_uses_the_same_mobile_name_contract(self):
        self.assertEqual(validate([host(zone='mobile', access_name='mobile-phone-01')]), [])
        for name in ('mobile-phone-00', 'mobile-phone-1', 'mobile-phone-001'):
            with self.subTest(name=name):
                self.assertTrue(any('access_name' in e for e in validate([host(zone='mobile', access_name=name)])))

    def test_casefold_cross_field_conflict_rejected(self):
        for field in ('id', 'aliases', 'ssh_alias', 'lan_alias', 'tailnet_name', 'access_name'):
            one = host()
            two = host(id='second', aliases=[], access_name='unit-node-02')
            two[field] = ['UNIT-NODE-01'] if field in ('aliases', 'lan_alias') else 'UNIT-NODE-01'
            with self.subTest(field=field):
                self.assertTrue(any('名称冲突' in e for e in validate([one, two])))

    def test_same_host_legacy_case_variants_remain_compatible(self):
        self.assertEqual(validate([host(aliases=['old-id', 'OLD-ID'],
                                        ssh_alias='old-id', tailnet_name='old-id')]), [])


class NamingProjections(unittest.TestCase):
    def test_new_and_legacy_ssh_names_share_exact_block(self):
        cfg = inventory_gen.ssh_config([host(ssh_alias='legacy-ssh')])
        self.assertIn('Host old-id legacy legacy-ssh unit-node-01\n', cfg)
        self.assertIn('HostName 192.168.77.9', cfg)
        self.assertIn('User root', cfg)

    def test_alias_reach_never_fakes_second_ssh_matching(self):
        cfg = inventory_gen.ssh_config([host(reach='alias', ssh_alias='legacy-ssh')])
        self.assertNotIn('HostName legacy-ssh', cfg)
        self.assertIn('unit-node-01', cfg)
        self.assertIn('未生成', cfg)
        self.assertNotIn('\nHost unit-node-01', cfg)

    def test_nodes_expose_names_and_actual_tailnet_name(self):
        h = host(tailnet_name='actual-os-name')
        node = json.loads(inventory_gen.nodes_json([h]))['nodes'][0]
        for key in ('id', 'access_name', 'display_name', 'tailnet_name'):
            self.assertEqual(node.get(key), h[key])

    def test_iterm_projection_is_complete_and_preserves_runtime_entry(self):
        hs = [host(ssh_alias='legacy-ssh'), host(id='candidate', status='proposed',
                  access_name='unit-node-02'), host(id='nas', os='unknown', access_name='home-nas-01')]
        rendered = inventory_gen.render(hs)
        self.assertIn('iterm2-fleet.json', rendered)
        data = json.loads(rendered['iterm2-fleet.json'])
        self.assertEqual(data['schema'], 1)
        self.assertEqual(len(data['hosts']), 3)
        ready, candidate, nas = data['hosts']
        self.assertTrue(ready['ssh_eligible'])
        self.assertEqual(ready['ssh_alias'], 'legacy-ssh')
        self.assertEqual(ready['legacy_profile_alias'], 'legacy-ssh')
        self.assertEqual(ready['ssh_target'], 'unit-node-01')
        self.assertEqual(ready['ssh_access_state'], 'generated')
        self.assertFalse(candidate['ssh_eligible'])
        self.assertIsNone(candidate['ssh_target'])
        self.assertFalse(nas['ssh_eligible'])
        self.assertEqual(rendered, inventory_gen.render(copy.deepcopy(hs)))

    def test_iterm_legacy_alias_targets_remain_honest(self):
        h = host(reach='alias', ssh_alias='legacy-ssh')
        row = json.loads(inventory_gen.iterm2_fleet_json([h]))['hosts'][0]
        self.assertTrue(row['ssh_eligible'])
        self.assertEqual(row['ssh_target'], 'legacy-ssh')
        self.assertEqual(row['ssh_access_state'], 'legacy-alias')

    def test_iterm_profile_identity_can_differ_from_ssh_runtime_alias(self):
        h = host(ssh_alias='legacy-ssh', legacy_profile_alias='old-profile')
        row = json.loads(inventory_gen.iterm2_fleet_json([h]))['hosts'][0]
        self.assertEqual(row['legacy_profile_alias'], 'old-profile')
        self.assertEqual(row['ssh_alias'], 'legacy-ssh')

    def test_existing_windows_ssh_profile_remains_legacy_compatible(self):
        h = host(os='windows', reach='tailnet', ssh_alias='win-old')
        row = json.loads(inventory_gen.iterm2_fleet_json([h]))['hosts'][0]
        self.assertTrue(row['ssh_eligible'])
        self.assertEqual(row['ssh_target'], 'win-old')
        self.assertEqual(row['ssh_access_state'], 'legacy-alias')
        self.assertNotIn('\nHost ', inventory_gen.ssh_config([h]))

    def test_windows_without_explicit_ssh_contract_is_not_connectable(self):
        h = host(os='windows')
        h.pop('ssh_user')
        row = json.loads(inventory_gen.iterm2_fleet_json([h]))['hosts'][0]
        self.assertFalse(row['ssh_eligible'])

    def test_collector_can_fallback_to_new_name_after_legacy_entry(self):
        attempts = []
        def resolves(name):
            attempts.append(name)
            return name == 'unit-node-01'
        self.assertEqual(collect.pick_ssh_name(host(ssh_alias='legacy-ssh'), resolves), 'unit-node-01')
        self.assertEqual(attempts[0], 'legacy-ssh')

    def test_state_names_are_metadata_and_history_identity_is_unchanged(self):
        record = {'state': 'up', 'fails': 2}
        collect.project_names(host(), record)
        self.assertEqual(record['access_name'], 'unit-node-01')
        self.assertEqual(record['display_name'], '单位节点 01')
        self.assertEqual(record['id'], 'old-id')
        self.assertEqual(record['fails'], 2)

    def test_swiftbar_displays_names_but_actions_and_history_use_stable_id(self):
        spec = importlib.util.spec_from_file_location('naming_plugin', ROOT / 'swiftbar/fleet.1m.py')
        plugin = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(plugin)
        state = {'ts': 1000, 'hosts': {'old-id': dict(host(), state='up')}}
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as local_state, patch.object(plugin, 'STATE', Path(local_state)), \
             patch.object(plugin, 'load', side_effect=lambda p: state if p.name == 'state.json' else {}), \
             patch.object(plugin, 'hawkui_custom_alerts', return_value=[]), \
             patch.object(plugin, 'cpu_sparkline', return_value='CPU_HISTORY') as spark, \
             redirect_stdout(output):
            plugin.main()
        text = output.getvalue()
        self.assertIn('单位节点 01', text)
        self.assertIn('unit-node-01', text)
        self.assertIn('old-id', text)
        self.assertIn('param2=old-id', text)
        spark.assert_called_once_with('old-id')

    def test_swiftbar_joins_local_names_onto_old_remote_state_without_changing_samples(self):
        spec = importlib.util.spec_from_file_location('old_state_plugin', ROOT / 'swiftbar/fleet.1m.py')
        plugin = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(plugin)
        state = {'ts': 1000, 'hosts': {'old-id': {'state': 'up', 'zone': 'lab', 'tier': 'T2'}}}
        before = copy.deepcopy(state)
        names = {'nodes': [{'id': 'old-id', 'access_name': 'unit-node-01', 'display_name': '单位节点 01'}]}
        output = io.StringIO()
        def load(path):
            return state if path.name == 'state.json' else names if path.name == 'nodes.json' else {}
        with tempfile.TemporaryDirectory() as local_state, patch.object(plugin, 'STATE', Path(local_state)), \
             patch.object(plugin, 'load', side_effect=load), \
             patch.object(plugin, 'hawkui_custom_alerts', return_value=[]), \
             patch.object(plugin, 'cpu_sparkline', return_value='') as spark, redirect_stdout(output):
            plugin.main()
        self.assertIn('单位节点 01 · unit-node-01', output.getvalue())
        self.assertIn('param2=old-id', output.getvalue())
        self.assertEqual(state, before)
        spark.assert_called_once_with('old-id')


class TailnetNameDrift(unittest.TestCase):
    def test_run_publishes_unknown_reading_when_cli_unavailable(self):
        h = host(tailnet_name='expected')
        with tempfile.TemporaryDirectory() as d, patch.object(drift_check, 'load_inventory', return_value=[h]), \
             patch.object(drift_check, 'tailscale_json', return_value=None), \
             patch.object(drift_check, 'generated_stale', return_value=False), \
             patch.object(drift_check, 'state_dir', return_value=Path(d)):
            result = drift_check.run()
            self.assertEqual(result['tailnet_names'][0]['state'], 'UNKNOWN')
            self.assertEqual(result['tailnet_names'][0]['reason'], 'tailscale-unavailable')
            self.assertEqual(json.loads(Path(d, 'drift.json').read_text()), result)

    def test_ip_match_cannot_hide_wrong_magicdns_label(self):
        h = host(tailnet_name='stale-name', tailnet_ip='100.64.0.1')
        peer = {'HostName': 'stale-name', 'DNSName': 'actual-name.tail123.ts.net.',
                'TailscaleIPs': ['100.64.0.1']}
        readings = drift_check.tailnet_name_readings([peer], [h])
        self.assertEqual(readings[0]['state'], 'DRIFT')
        self.assertEqual(readings[0]['actual'], 'actual-name')
        self.assertTrue(any(f['kind'] == 'tailnet-name' for f in drift_check.compare([peer], [h])))

    def test_dns_label_not_os_hostname_is_authority(self):
        h = host(tailnet_name='unit-node-01', tailnet_ip='100.64.0.1')
        p = {'HostName': 'old-os', 'DNSName': 'Unit-Node-01.tail123.ts.net.', 'TailscaleIPs': ['100.64.0.1']}
        self.assertEqual(drift_check.tailnet_name_readings([p], [h])[0]['state'], 'MATCH')

    def test_missing_peer_cli_or_dns_are_unknown(self):
        h = host(tailnet_name='expected', tailnet_ip='100.64.0.1')
        for peers in (None, [], [{'HostName': 'expected', 'TailscaleIPs': ['100.64.0.1']} ]):
            with self.subTest(peers=peers):
                self.assertEqual(drift_check.tailnet_name_readings(peers, [h])[0]['state'], 'UNKNOWN')

    def test_ambiguous_match_is_unknown(self):
        h = host(tailnet_name='old', tailnet_ip='100.64.0.1')
        peers = [{'DNSName': 'old.tail123.ts.net.', 'TailscaleIPs': ['100.64.0.2']},
                 {'DNSName': 'new.tail123.ts.net.', 'TailscaleIPs': ['100.64.0.1']}]
        self.assertEqual(drift_check.tailnet_name_readings(peers, [h])[0]['state'], 'UNKNOWN')


if __name__ == '__main__':
    unittest.main()
