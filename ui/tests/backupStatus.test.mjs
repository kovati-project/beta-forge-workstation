// Run with `npm test`. A backup with skipped items is not shown as plain success.

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { backupResultNotice, backupState } from '../src/utils/backupStatus.js';

test('a clean success is a success', () => {
  const s = backupState({ status: 'success', failed: [], skipped: [] });
  assert.equal(s.kind, 'success');
  assert.equal(s.label, 'success');
});

test('success without a skipped field (older API) is still a success', () => {
  assert.equal(backupState({ status: 'success' }).kind, 'success');
});

test('success with skipped items is its own state and lists them', () => {
  const s = backupState({ status: 'success', failed: [], skipped: ['qdrant: volume not found', 'docker-env: not present'] });
  assert.equal(s.kind, 'skipped');
  assert.equal(s.label, 'completed with 2 skipped');
  assert.match(s.title, /qdrant: volume not found; docker-env: not present/);
});

test('a failed run stays failed even when it also skipped things', () => {
  const s = backupState({ status: 'fail', failed: ['open-webui'], skipped: ['x: y'] });
  assert.equal(s.kind, 'fail');
  assert.match(s.title, /open-webui/);
});

test('incomplete and unknown statuses are not shown as success', () => {
  assert.equal(backupState({ status: 'incomplete' }).kind, 'incomplete');
  assert.equal(backupState({ status: 'weird' }).kind, 'fail');
  assert.equal(backupState(null).kind, 'fail');
});

test('Start Backup: a clean run says complete', () => {
  const n = backupResultNotice({ status: 'success', failed: [], skipped: [] });
  assert.equal(n.tone, 'ok');
  assert.match(n.text, /^Backup complete\./);
  assert.deepEqual(n.items, []);
});

test('Start Backup: skipped items are shown, not "Backup complete"', () => {
  const n = backupResultNotice({ status: 'success', failed: [], skipped: ['dify: volume not found', 'x: not present'] });
  assert.equal(n.tone, 'warn');
  assert.match(n.text, /completed with 2 skipped/);
  assert.doesNotMatch(n.text, /^Backup complete\./);
  assert.deepEqual(n.items, ['dify: volume not found', 'x: not present']);
});

test('Start Backup: when the run could not be read it does not claim a clean success', () => {
  const n = backupResultNotice(null);
  assert.equal(n.tone, 'warn');
  assert.match(n.text, /could not be read/);
});

test('Start Backup: a failed or incomplete run is not reported as complete', () => {
  const f = backupResultNotice({ status: 'fail', failed: ['open-webui'], skipped: [] });
  assert.equal(f.tone, 'fail');
  assert.deepEqual(f.items, ['open-webui']);
  assert.equal(backupResultNotice({ status: 'incomplete' }).tone, 'warn');
});
