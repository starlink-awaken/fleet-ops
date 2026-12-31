import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { createContext, runInContext } from 'node:vm';

// Evaluate the real pure summary functions; never mount or fetch a live service.
const context = createContext({ Vue: { createApp: () => ({ mount() {} }) } });
const app = readFileSync(new URL('../hawkui/web/app.js', import.meta.url), 'utf8');
const summaries = runInContext(`${app}\n({ passiveFleetCoverage, serviceObservationSummary, roleObservationSummary, configBackupObservationSummary, unitServiceObservationSummary, unitEndpointObservationSummary, incidentObservationSummary, CONFIG_BACKUP_HOSTS, ROLE_UNIT_NAMES, UNIT_SERVICE_NAMES, UNIT_ENDPOINT_NAMES })`, context);
const rows = (names, value) => Object.fromEntries(Object.keys(names).map(name => [name, value]));

test('fresh service sample is not a success verdict', () => {
  assert.equal(summaries.serviceObservationSummary({ state: 'FRESH', endpoints: { fixture: { status: 'DEGRADED' } } }).tone, 'warn');
  assert.equal(summaries.serviceObservationSummary({ state: 'FRESH', endpoints: {}, retired_count: 1 }).tone, 'idle');
  assert.equal(summaries.serviceObservationSummary({ state: 'FRESH', endpoints: { fixture: { status: 'PASS' } }, summary_available: false }).tone, 'warn');
  assert.equal(summaries.serviceObservationSummary({ state: 'FRESH', endpoints: { fixture: { status: 'PASS' } } }).tone, 'warn');
});

test('backup coverage requires exact expected host identities and valid recent evidence', () => {
  const valid = { attempt: 'PASS', archive: 'VERIFIED', late: false };
  assert.equal(summaries.configBackupObservationSummary({ state: 'FRESH', hosts: rows(summaries.CONFIG_BACKUP_HOSTS, valid) }).tone, 'ok');
  assert.equal(summaries.configBackupObservationSummary({ state: 'FRESH', hosts: { fakeA: valid, fakeB: valid } }).tone, 'warn');
  assert.equal(summaries.configBackupObservationSummary({ state: 'FRESH', hosts: rows(summaries.CONFIG_BACKUP_HOSTS, { ...valid, late: true }) }).tone, 'warn');
});

test('unit and endpoint summaries require identities and current alert evidence', () => {
  const up = { state: 'UP' };
  assert.equal(summaries.unitServiceObservationSummary({ state: 'FRESH', hosts: rows(summaries.UNIT_SERVICE_NAMES, up) }).tone, 'ok');
  assert.equal(summaries.unitServiceObservationSummary({ state: 'FRESH', hosts: { a: up, b: up, c: up } }).tone, 'warn');
  const reading = { state: 'FRESH', endpoints: rows(summaries.UNIT_ENDPOINT_NAMES, up) };
  assert.equal(summaries.unitEndpointObservationSummary(reading, { state: 'FRESH', firing: [] }).tone, 'ok');
  assert.equal(summaries.unitEndpointObservationSummary(reading, { state: 'STALE', firing: [] }).tone, 'warn');
});

test('incident zero only means no unresolved events with fresh ledger and verified source', () => {
  const reading = { ledger_status: 'FRESH', source: { status: 'FRESH' }, counts: { open_service: 0, open_source: 0 } };
  assert.equal(summaries.incidentObservationSummary(reading).tone, 'ok');
  assert.equal(summaries.incidentObservationSummary({ ...reading, source: { status: 'MISSING' } }).tone, 'warn');
  assert.equal(summaries.incidentObservationSummary({ ...reading, counts: { open_source: 0 } }).tone, 'warn');
  assert.equal(summaries.incidentObservationSummary({ ...reading, counts: { open_service: 2, open_source: 0 } }).tone, 'warn');
});

test('role health requires exact unit identity', () => {
  const net = { last_successful_sample: { state: 'FRESH' }, latest_attempt: { state: 'FRESH', result: 'PASS' }, current_path: 'lan', clock_synchronized: true, units: rows(summaries.ROLE_UNIT_NAMES, 'active') };
  const ops = { state: 'FRESH', metrics: { cpu_used_pct: 1, mem_used_pct: 2, disk_used_pct: 3 } };
  const reading = { state: 'FRESH', roles: { 'infra-ops-01': ops, 'infra-net-01': net } };
  assert.equal(summaries.roleObservationSummary(reading).tone, 'ok');
  reading.roles['infra-net-01'] = { ...net, units: { a: 'active', b: 'active', c: 'active' } };
  assert.equal(summaries.roleObservationSummary(reading).tone, 'warn');
});

test('service coverage must be complete and known, not a passing subset', () => {
  const endpoints = { a: { status: 'PASS' }, b: { status: 'PASS' } };
  const complete = { state: 'COMPLETE', provenance: 'inventory_lifecycle', expected_active: 2, observed_unique: 2, missing_count: 0, unexpected_count: 0, retired_count: 0 };
  const reading = { state: 'FRESH', endpoints, coverage: complete };
  assert.equal(summaries.serviceObservationSummary(reading).tone, 'ok');
  assert.equal(summaries.serviceObservationSummary({ ...reading, endpoints: { a: endpoints.a }, coverage: { ...complete, state: 'PARTIAL', observed_unique: 1, missing_count: 1 } }).tone, 'warn');
  assert.equal(summaries.serviceObservationSummary({ ...reading, coverage: { ...complete, state: 'INVALID' } }).tone, 'warn');
  assert.equal(summaries.serviceObservationSummary({ ...reading, endpoints: { a: endpoints.a, b: { status: 'DEGRADED' } } }).tone, 'warn');
  assert.equal(summaries.serviceObservationSummary({ ...reading, summary_available: false }).tone, 'warn');
  assert.equal(summaries.serviceObservationSummary({ state: 'FRESH', endpoints: {}, coverage: { ...complete, expected_active: 0, observed_unique: 0, retired_count: 2 } }).tone, 'idle');
  assert.equal(summaries.serviceObservationSummary({ state: 'FRESH', endpoints: {}, coverage: { ...complete, expected_active: 0, observed_unique: 0 } }).tone, 'warn');
  assert.equal(summaries.serviceObservationSummary({ ...reading, state: 'STALE' }).tone, 'warn');
});


const fleetSnapshot = () => ({ts: 1900, stale_after_s: 900, host_count: 4, data_state: 'KNOWN', passive_coverage: {
  schema: 'fleet.snapshot-coverage/v1', scope: 'PASSIVE_SNAPSHOT_COUNT_ONLY', inventory_state: 'DECLARED',
  snapshot_state: 'CURRENT', business_health: 'UNKNOWN', execution_authority: false,
  denominator_semantics: 'declared_hosts_not_required_probe_targets', observed_at_epoch: 1900,
  expires_at_epoch: 2800, counts_valid_until_epoch: 2600, ttl_seconds: 900,
  coverage: {declared_host_count: 4, snapshot_host_count: 4, declared_hosts_in_snapshot: 3,
    declared_missing_count: 1, unexpected_snapshot_count: 1, fresh_successful_observations: 2,
    fresh_successful_new_round: 1, fresh_successful_carried_forward: 1, fresh_attempt_count: 3}
}});

test('passive fleet coverage presents distinct declared/snapshot/new/carried/attempt counts', () => {
  const result = summaries.passiveFleetCoverage(fleetSnapshot(), 2000000);
  assert.equal(result.state, 'CURRENT');
  assert.equal(result.counts.declared_missing_count, 1);
  assert.equal(result.counts.fresh_successful_new_round, 1);
  assert.equal(result.counts.fresh_successful_carried_forward, 1);
});

test('passive coverage expires at earliest observation deadline, even with unexpired fleet snapshot', () => {
  const sample = fleetSnapshot();
  assert.equal(summaries.passiveFleetCoverage(sample, 2599999).state, 'CURRENT');
  const expired = summaries.passiveFleetCoverage(sample, 2600000);
  assert.equal(expired.state, 'STALE'); assert.equal(expired.counts, null);
  delete sample.passive_coverage.counts_valid_until_epoch;
  assert.equal(summaries.passiveFleetCoverage(sample, 2000000).counts, null);
});

test('passive coverage preserves measured zero and unknown denominator as distinct cases', () => {
  const sample = fleetSnapshot(); const c = sample.passive_coverage.coverage;
  sample.passive_coverage.inventory_state = 'UNKNOWN';
  Object.assign(c, {declared_host_count: null, declared_hosts_in_snapshot: null, declared_missing_count: null,
    unexpected_snapshot_count: null, fresh_successful_observations: 0, fresh_successful_new_round: 0,
    fresh_successful_carried_forward: 0});
  const result = summaries.passiveFleetCoverage(sample, 2000000);
  assert.equal(result.state, 'CURRENT'); assert.equal(result.counts.fresh_successful_observations, 0);
  assert.equal(result.counts.declared_host_count, null);
});

test('passive coverage rejects inconsistent counts, future times, stale/failed reads, and unexpected authority', () => {
  for (const mutate of [s => s.data_state = 'UNKNOWN', s => s.ts = 1901, s => s.host_count = 3,
    s => s.passive_coverage.snapshot_state = 'STALE', s => s.passive_coverage.execution_authority = true,
    s => s.passive_coverage.coverage.fresh_successful_new_round = 2,
    s => s.passive_coverage.coverage.declared_missing_count = 0,
    s => s.passive_coverage.counts_valid_until_epoch = 2801]) {
    const sample = fleetSnapshot(); mutate(sample);
    assert.equal(summaries.passiveFleetCoverage(sample, 2000000).counts, null);
  }
  assert.equal(summaries.passiveFleetCoverage(fleetSnapshot(), 1899999).counts, null);
  assert.equal(summaries.passiveFleetCoverage(null, 2000000).counts, null);
});
