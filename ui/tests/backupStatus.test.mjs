// Run with `npm test`. A backup with skipped items is not shown as plain success.

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  backupProblems, backupResultNotice, backupState, historyRequest, historyView, HISTORY_MAX,
} from '../src/utils/backupStatus.js';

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

const HOUR = 3600;
const health = (over) => ({
  data_available: true, last_run_status: 'success', last_run_age_seconds: HOUR,
  last_success_age_seconds: HOUR, failed: false, overdue: false, overdue_after_seconds: 26 * HOUR,
  ...over,
});

test('backup health: nothing to say when all is well or the API reports none', () => {
  assert.deepEqual(backupProblems(health()), []);
  assert.deepEqual(backupProblems(undefined), []);
});

test('backup health: no data is a problem of its own, not a pass', () => {
  const [p, ...rest] = backupProblems(health({ data_available: false }));
  assert.equal(p.title, 'No backup data');
  assert.deepEqual(rest, []);
});

test('backup health: a folder that cannot be listed is said in place of no data', () => {
  const p = backupProblems(health({ data_available: false }), 'The backup folder cannot be read.');
  assert.deepEqual(p, [{ key: 'runs_error', title: 'Backups cannot be listed', text: 'The backup folder cannot be read.' }]);
  assert.deepEqual(backupProblems(health(), null), []);
});

test('backup health: failed and overdue are both said', () => {
  const p = backupProblems(health({
    failed: true, overdue: true, last_run_age_seconds: HOUR, last_success_age_seconds: 75 * HOUR,
  }));
  assert.deepEqual(p.map((x) => x.title), ['Backup failed', 'Backup overdue']);
  assert.match(p[0].text, /1 hour ago/);
  assert.equal(p[1].text, 'The last successful run was 3 days ago; the limit is 26 hours.');
});

test('backup health: overdue with no successful run at all', () => {
  const p = backupProblems(health({ overdue: true, last_success_age_seconds: null }));
  assert.equal(p[0].text, 'No backup run has succeeded.');
});

test('backup health: minutes under an hour, never "0 hours ago"', () => {
  const text = (age) => backupProblems(health({ failed: true, last_run_age_seconds: age }))[0].text;
  assert.match(text(0), /, less than a minute ago,/);
  assert.match(text(60), /, 1 minute ago,/);
  assert.match(text(HOUR - 1), /, 59 minutes ago,/);
  assert.match(text(HOUR), /, 1 hour ago,/);
});

test('backup health: an age just over the limit does not read as the limit', () => {
  const [p] = backupProblems(health({ overdue: true, last_success_age_seconds: 26 * HOUR + 1 }));
  assert.equal(p.text, 'The last successful run was 27 hours ago; the limit is 26 hours.');
});

test('an unreadable run is its own state, never a success', () => {
  assert.equal(backupState({ status: 'unreadable' }).kind, 'unreadable');
  assert.equal(backupResultNotice({ status: 'unreadable' }).tone, 'warn');
});

test('at the most the API lists, nothing more is asked for and a full answer is not called "all"', () => {
  assert.equal(historyRequest(HISTORY_MAX - 10), HISTORY_MAX - 9);
  assert.equal(historyRequest(HISTORY_MAX), HISTORY_MAX);
  const full = historyView(Array.from({ length: HISTORY_MAX }, () => ({})), HISTORY_MAX);
  assert.equal(full.hasMore, false);
  assert.equal(full.heading, `History (last ${HISTORY_MAX})`);
});
