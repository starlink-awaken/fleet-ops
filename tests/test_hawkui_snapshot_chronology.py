"""Hermetic HawkUI snapshot freshness contract; no server startup or host reads."""
import ast
import json
import math
import os
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402
from types import SimpleNamespace

from hawkui.observation import is_stale, project_host, state_age, valid_epoch, passive_snapshot_coverage

ROOT = Path(__file__).resolve().parent.parent


class SnapshotChronology(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / 'state.json'
        self.clock = SimpleNamespace(time=lambda: 1000.0)
        self.good = {'ts': 900, 'hosts': {'synthetic-node': {'state': 'up'}}}
        self.cache = {'state': None, 'state_mtime': 0.0, 'state_error': None}
        tree = ast.parse((ROOT / 'hawkui/server.py').read_text())
        funcs = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                 and node.name in ('read_state', 'build_snapshot')]
        self.env = dict(time=self.clock, math=math, json=json, FLEET_STATE=self.path.parent,
                        _cache=self.cache, valid_epoch=valid_epoch, is_stale=is_stale, state_age=state_age,
                        project_host=project_host, passive_snapshot_coverage=passive_snapshot_coverage, reach_confirm=lambda: 2, INVENTORY={},
                        ssh_provisioned=lambda _: False, resolve_ssh_alias=lambda _: '',
                        NODE_TYPES_BY_HOST={}, NODE_TYPE_LABELS={}, fault_layer=lambda *_: 'ok',
                        read_fleet_alerts=lambda: {}, evaluate_thresholds=lambda: [], CONFIG={'thresholds': []})
        exec(compile(ast.Module(body=funcs, type_ignores=[]), 'hawkui/server.py', 'exec'), self.env)
        self.revision = 0

    def write(self, state):
        self.revision += 1
        self.path.write_text(json.dumps(state))
        os.utime(self.path, (1000 + self.revision, 1000 + self.revision))

    def read(self):
        return self.env['read_state']()

    def overview(self):
        return self.env['build_snapshot']()

    def test_future_and_oversized_epochs_cannot_replace_last_good(self):
        self.write(self.good)
        self.assertEqual(self.read(), self.good)
        for ts in (1001, 10**400, float('inf'), True, 0, -1):
            with self.subTest(ts=str(ts)[:30]):
                self.write({'ts': ts, 'hosts': {'other': {'state': 'up'}}})
                self.assertEqual(self.read(), self.good)
                self.assertEqual(self.cache['state_error'], 'invalid_snapshot')
                before = (self.path.read_bytes(), self.path.stat().st_mtime_ns)
                data = self.overview()
                self.assertEqual((self.path.read_bytes(), self.path.stat().st_mtime_ns), before)
                self.assertEqual(data['data_state'], 'UNKNOWN')
                self.assertTrue(data['stale'])
                self.assertEqual(data['ts'], self.good['ts'])
                self.assertEqual(data['passive_coverage']['snapshot_state'], 'INVALID')
                self.assertIsNone(data['passive_coverage']['coverage']['snapshot_host_count'])

    def test_future_first_observation_is_unknown_not_clean(self):
        self.write({'ts': 1001, 'hosts': {'other': {'state': 'up'}}})
        data = self.overview()
        self.assertEqual(data['data_state'], 'UNKNOWN')
        self.assertIsNone(data['ts'])
        self.assertTrue(data['stale'])
        self.assertEqual(data['hosts'], {})

    def test_clock_rollback_never_certifies_cached_future_data(self):
        self.write(self.good)
        self.assertEqual(self.read(), self.good)
        self.clock.time = lambda: 850.0
        data = self.overview()
        self.assertEqual(data['data_state'], 'UNKNOWN')
        self.assertIsNone(data['ts'])
        self.assertTrue(data['stale'])
        self.clock.time = lambda: 1000.0
        self.assertEqual(self.overview()['data_state'], 'KNOWN')

    def test_valid_new_sample_recovers_after_invalid_input(self):
        self.write(self.good)
        self.assertEqual(self.read(), self.good)
        self.write({'ts': 1001, 'hosts': {'other': {'state': 'up'}}})
        self.assertEqual(self.overview()['data_state'], 'UNKNOWN')
        new = {'ts': 999, 'hosts': {'synthetic-node': {'state': 'up'}}}
        self.write(new)
        self.assertEqual(self.read(), new)
        self.assertEqual(self.overview()['data_state'], 'KNOWN')
        self.assertFalse(self.overview()['stale'])

    def test_ordinary_stale_sample_is_known_but_not_current(self):
        self.write({'ts': 1, 'hosts': {'synthetic-node': {'state': 'up'}}})
        data = self.overview()
        self.assertEqual(data['data_state'], 'KNOWN')
        self.assertTrue(data['stale'])
        self.assertEqual(data['ts'], 1)
        self.assertEqual(data['passive_coverage']['snapshot_state'], 'STALE')
        self.assertIsNone(data['passive_coverage']['coverage']['fresh_successful_observations'])


if __name__ == '__main__':
    unittest.main()
