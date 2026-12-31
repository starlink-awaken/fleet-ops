import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { createContext, runInContext } from 'node:vm';

// Evaluate the real pure summary functions; never mount or fetch a live service.
const context = createContext({ Vue: { createApp: () => ({ mount() {} }) } });
const app = readFileSync(new URL('../hawkui/web/app.js', import.meta.url), 'utf8');
const summaries = runInContext(`${app}\n({ serviceObservationSummary, roleObservationSummary, configBackupObservationSummary, unitServiceObservationSummary, unitEndpointObservationSummary, incidentObservationSummary, CONFIG_BACKUP_HOSTS, ROLE_UNIT_NAMES, UNIT_SERVICE_NAMES, UNIT_ENDPOINT_NAMES })`, context);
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
