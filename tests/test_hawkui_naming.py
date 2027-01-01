"""HawkUI 名称投影的离线合同；执行实际函数 AST，避免加载 aiohttp 或现场配置。"""
import ast
import asyncio
import copy
import json
import shutil
import time
import tomllib
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from unittest.mock import AsyncMock

from hawkui.observation import is_stale, project_host, state_age, valid_epoch, passive_snapshot_coverage

ROOT = Path(__file__).resolve().parent.parent


def server_functions(*names, **bindings):
    tree = ast.parse((ROOT / 'hawkui/server.py').read_text())
    functions = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names]
    assert len(functions) == len(names)
    env = dict(time=time, asyncio=asyncio, json=json, valid_epoch=valid_epoch,
               is_stale=is_stale, state_age=state_age, project_host=project_host, passive_snapshot_coverage=passive_snapshot_coverage,
               shutil=shutil, tomllib=tomllib, HUB_ALIAS='control-01')
    env.update(bindings)
    exec(compile(ast.Module(body=functions, type_ignores=[]), 'hawkui/server.py', 'exec'), env)
    return env


class HawkNaming(unittest.TestCase):
    def setUp(self):
        self.host = dict(id='old-id', access_name='unit-node-01', display_name='单位节点 01',
                         zone='lab', tier='T2', role='worker', aliases=[])
        self.state = {'ts': time.time(), 'hosts': {'old-id': {'state': 'up'}}}

    def test_old_state_gains_authoritative_inventory_names(self):
        labels = {'compute': '算力', 'app': '应用'}
        cases = (({'old-id': ['compute', 'app']}, ['compute', 'app']), ({}, []))
        for node_types_by_host, expected_types in cases:
            with self.subTest(node_types_by_host=node_types_by_host):
                env = server_functions(
                    'build_snapshot', 'reach_confirm', 'fault_layer', 'ssh_provisioned',
                    INVENTORY={'old-id': self.host},
                    NODE_TYPE_LABELS=labels, NODE_TYPES_BY_HOST=node_types_by_host,
                    read_state=lambda: copy.deepcopy(self.state), _cache={'state_error': None}, resolve_ssh_alias=lambda hid: 'old-ssh',
                    read_fleet_alerts=lambda: {}, evaluate_thresholds=lambda: [], CONFIG={'thresholds': []},
                    FLEET_THRESHOLDS_PATH=ROOT / 'no-such-thresholds.toml',
                )
                snapshot = env['build_snapshot']()
                self.assertEqual(set(snapshot['hosts']), {'old-id'})
                self.assertEqual(snapshot['node_type_labels'], labels)
                row = snapshot['hosts']['old-id']
                self.assertEqual(row.get('access_name'), 'unit-node-01')
                self.assertEqual(row.get('display_name'), '单位节点 01')
                self.assertEqual(row['ssh_alias'], 'old-ssh')
                self.assertEqual(row['node_types'], expected_types)

    def test_topology_keeps_node_and_link_identity(self):
        proc = type('Proc', (), {'communicate': AsyncMock(return_value=(b'{}', b''))})()
        fake_asyncio = type('Asyncio', (), {'create_subprocess_exec': AsyncMock(return_value=proc),
                      'subprocess': asyncio.subprocess, 'wait_for': staticmethod(asyncio.wait_for),
                      'TimeoutError': asyncio.TimeoutError})
        env = server_functions('build_topology', INVENTORY={'old-id': self.host},
               read_state=lambda: copy.deepcopy(self.state), _topo_cache={'at': 0, 'data': None})
        env['asyncio'] = fake_asyncio
        topology = asyncio.run(env['build_topology']())
        row = topology['nodes'][0]
        self.assertEqual(row['id'], 'old-id')
        self.assertEqual(row.get('name'), '单位节点 01')
        self.assertEqual(row.get('access_name'), 'unit-node-01')

    def test_topology_hub_falls_back_when_tailnet_unavailable(self):
        """tailscale 不可用时 hub 必须回退 control-01。

        回归：旧实现用 "" == "" 去比 tailnet_name，导致清单里第一个"空 tailnet 名"
        的主机被误判成 hub（实测曾把 hub 认成 nas）。
        """
        proc = type('Proc', (), {'communicate': AsyncMock(return_value=(b'{}', b''))})()
        fake_asyncio = type('Asyncio', (), {'create_subprocess_exec': AsyncMock(return_value=proc),
                      'subprocess': asyncio.subprocess, 'wait_for': staticmethod(asyncio.wait_for),
                      'TimeoutError': asyncio.TimeoutError})
        inventory = {
            'nas-id': dict(id='nas-id', access_name='home-nas-01', display_name='家庭 NAS',
                            zone='home', tier='T2', role='nas', aliases=[]),
            'control-01': dict(id='control-01', access_name='home-mac-01', display_name='家庭中枢',
                               zone='home', tier='T0', role='hub', aliases=[]),
        }
        env = server_functions('build_topology', INVENTORY=inventory,
               read_state=lambda: copy.deepcopy(self.state), _topo_cache={'at': 0, 'data': None})
        env['asyncio'] = fake_asyncio
        topology = asyncio.run(env['build_topology']())
        self.assertEqual(topology['hub'], 'control-01')
        self.assertEqual(topology['links'], [])

    def test_template_renders_names_but_exec_selects_stable_id(self):
        text = (ROOT / 'hawkui/web/index.html').read_text()
        self.assertIn(':value="h.id">{{ hostLabel(h) }}', text)
        self.assertIn('{{ hostLabel(detail) }}', text)
        self.assertIn('{{ hostLabel(h) }}', text)
        self.assertIn('ID {{ h.id }}', text)


if __name__ == '__main__':
    unittest.main()
