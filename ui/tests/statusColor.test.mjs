// #288: one status → colour mapping for dots, tags, tiles and the top bar.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { statusColor, statusLabel, isErrorStatus } from '../src/utils/statusColor.js';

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
