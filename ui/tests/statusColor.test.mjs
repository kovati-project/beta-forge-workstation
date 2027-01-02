// #288: one status → colour mapping for dots, tags, tiles and the top bar.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { statusColor, statusDetail, statusLabel, isErrorStatus, isSwitchedOn } from '../src/utils/statusColor.js';

test('statuses map to one colour each; anything unknown is gray', () => {
  assert.equal(statusColor('running'), 'green');
  for (const s of ['starting', 'stopping', 'restarting', 'degraded', 'paused']) assert.equal(statusColor(s), 'amber', s);
  for (const s of ['error', 'dead', 'unhealthy']) assert.equal(statusColor(s), 'red', s);
  for (const s of ['stopped', 'exited', 'not_deployed', 'weird', undefined, null, '']) assert.equal(statusColor(s), 'gray', String(s));
  // Not inherited object keys.
  assert.equal(statusColor('toString'), 'gray');
});

test('errors are counted apart from idle', () => {
  assert.equal(isErrorStatus('error'), true);
  assert.equal(isErrorStatus('stopped'), false);
  assert.equal(isErrorStatus(undefined), false);
});

test('labels: capitalised, underscores spaced, Unknown when missing', () => {
  assert.equal(statusLabel('running'), 'Running');
  assert.equal(statusLabel('not_deployed'), 'Not deployed');
  assert.equal(statusLabel(undefined), 'Unknown');
  assert.equal(statusLabel(''), 'Unknown');
});

// #246: status_detail says why a running service is degraded.
test('statusDetail is the backend reason for a degraded service only', () => {
  const why = 'transcription probe failed: HTTP 500';
  assert.equal(statusDetail({ status: 'degraded', status_detail: why }), why);
  assert.equal(statusDetail({ status: 'degraded', status_detail: `  ${why}\n` }), why);
  assert.equal(statusDetail({ status: 'degraded', status_detail: null }), null);
  assert.equal(statusDetail({ status: 'degraded', status_detail: '   ' }), null);
  assert.equal(statusDetail({ status: 'degraded' }), null);
  // a pending start/stop laid over the status: the old reason no longer applies
  assert.equal(statusDetail({ status: 'starting', status_detail: why }), null);
  assert.equal(statusDetail({ status: 'running', status_detail: why }), null);
  assert.equal(statusDetail(undefined), null);
  assert.equal(statusDetail(null), null);
});

test('a training job that has ended says how', () => {
  assert.equal(statusDetail({ status: 'stopped', status_detail: 'finished' }), 'finished');
  assert.equal(statusDetail({ status: 'error', status_detail: 'failed (out of memory)' }), 'failed (out of memory)');
  assert.equal(statusDetail({ status: 'stopped', status_detail: null }), null);
});

test('a crash loop is an error with a reason', () => {
  const why = 'restarted 7 times, last exit code 1';
  assert.equal(statusColor('crash_loop'), 'red');
  assert.equal(isErrorStatus('crash_loop'), true);
  assert.equal(statusLabel('crash_loop'), 'Crash loop');
  assert.equal(statusDetail({ status: 'crash_loop', status_detail: why }), why);
});

test('the switch is on for what Docker keeps up', () => {
  for (const s of ['running', 'restarting', 'crash_loop']) assert.equal(isSwitchedOn(s), true, s);
  for (const s of ['stopped', 'error', 'starting', 'stopping', 'paused', undefined]) assert.equal(isSwitchedOn(s), false, String(s));
});
