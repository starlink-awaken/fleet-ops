"""Read-only fleet coverage; synthetic state only, no host identifiers in output."""
import copy
import json
import unittest

from hawkui.observation import passive_snapshot_coverage, project_host, STALE_AFTER_S

NOW=2000


def report(state, inventory, error=None, now=NOW):
    hosts={k:project_host(k,v,state,now) for k,v in state['hosts'].items()}
    before=copy.deepcopy((state,inventory,hosts))
    result=passive_snapshot_coverage(state,hosts,inventory,now,error)
    assert (state,inventory,hosts)==before
    return result


class Coverage(unittest.TestCase):
    def test_partial_coverage_counts_new_carried_and_missing(self):
        state={'ts':1900,'collection_scope':'partial','selected_host_ids':['fresh-private'], 'hosts':{
            'fresh-private':{'state':'up','observed_at':1900,'attempted_at':1900,'observation_result':'success'},
            'carried-private':{'state':'up','observed_at':1700,'attempted_at':1700,'observation_result':'success'},
            'stale-private':{'state':'up','observed_at':100,'attempted_at':100,'observation_result':'success'},
            'failed-private':{'state':'down','attempted_at':1900,'observation_result':'timeout'}}}
        inventory={k:{} for k in ('fresh-private','carried-private','stale-private','missing-private')}
        r=report(state,inventory);c=r['coverage']
        self.assertEqual(r['snapshot_state'],'CURRENT');self.assertEqual((c['declared_host_count'],c['snapshot_host_count'],c['declared_hosts_in_snapshot'],c['declared_missing_count'],c['unexpected_snapshot_count']),(4,4,3,1,1))
        self.assertEqual((c['fresh_successful_observations'],c['fresh_successful_new_round'],c['fresh_successful_carried_forward'],c['fresh_attempt_count']),(2,1,1,3))
        self.assertEqual(r['expires_at_epoch'],1900+STALE_AFTER_S)
        self.assertEqual(r['counts_valid_until_epoch'],1700+STALE_AFTER_S)
        self.assertNotIn('private',json.dumps(r));self.assertEqual(r['business_health'],'UNKNOWN');self.assertFalse(r['execution_authority'])

    def test_stale_or_failed_reader_never_certifies_last_good(self):
        state={'ts':1000,'hosts':{'old':{'state':'up'}}}
        for error,expected in [(None,'STALE'),('unavailable','UNAVAILABLE'),('invalid_snapshot','INVALID')]:
            with self.subTest(error=error):
                r=report(state,{'old':{}},error=error);self.assertEqual(r['snapshot_state'],expected)
                self.assertEqual(r['coverage']['declared_host_count'],1)
                self.assertIsNone(r['counts_valid_until_epoch'])
                self.assertTrue(all(v is None for k,v in r['coverage'].items() if k!='declared_host_count'))

    def test_unknown_inventory_not_zero_and_zero_success_is_measured(self):
        state={'ts':1900,'hosts':{'failed':{'state':'down','attempted_at':1900,'observation_result':'timeout'}}}
        r=report(state,{})
        self.assertEqual(r['inventory_state'],'UNKNOWN');self.assertIsNone(r['coverage']['declared_host_count'])
        self.assertEqual(r['coverage']['snapshot_host_count'],1);self.assertEqual(r['coverage']['fresh_successful_observations'],0)
        self.assertEqual(r['coverage']['fresh_attempt_count'],1);self.assertIsNone(r['coverage']['declared_missing_count'])
        self.assertEqual(r['counts_valid_until_epoch'],1900+STALE_AFTER_S)

    def test_older_attempt_expires_before_snapshot_even_without_success(self):
        state={'ts':1900,'hosts':{'failed':{'state':'down','attempted_at':1500,'observation_result':'timeout'}}}
        r=report(state,{'failed':{}})
        self.assertEqual(r['coverage']['fresh_successful_observations'],0)
        self.assertEqual(r['coverage']['fresh_attempt_count'],1)
        self.assertEqual(r['counts_valid_until_epoch'],1500+STALE_AFTER_S)

    def test_invalid_snapshot_and_oversized_or_future_epochs_are_unknown(self):
        for ts in (10**400, NOW+1, False, 0):
            r=passive_snapshot_coverage({'ts':ts},{'x':{}},{'x':{}},NOW)
            self.assertEqual(r['snapshot_state'],'INVALID');self.assertIsNone(r['observed_at_epoch']);self.assertIsNone(r['coverage']['fresh_successful_observations'])

    def test_known_current_snapshot_with_no_rows_is_invalid_not_empty_success(self):
        r=passive_snapshot_coverage({'ts':1900},{},{'x':{}},NOW)
        self.assertEqual(r['snapshot_state'],'INVALID');self.assertIsNone(r['coverage']['snapshot_host_count'])


if __name__=='__main__':
    unittest.main()
