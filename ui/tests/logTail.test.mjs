// Run with `npm test` (node --test, no extra dependencies).
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { createReplayFilter, lastLogTimestamp, logTimestamp } from '../src/utils/logTail.js';

const L = (s, text = 'x') => `2026-11-29T10:00:${s}.123456789Z ${text}`;

test('timestamp is read from the start of a docker line', () => {
  assert.equal(logTimestamp(L('01')), '2026-11-29T10:00:01.123456789Z');
  assert.equal(logTimestamp('2026-11-29T10:00:01.123456789Z'), '2026-11-29T10:00:01.123456789Z');
  assert.equal(logTimestamp('no timestamp here'), null);
  assert.equal(logTimestamp('  2026-11-29T10:00:01.123456789Z indented'), null);
  assert.equal(logTimestamp(undefined), null);
});

test('last timestamp skips lines that have none', () => {
  assert.equal(lastLogTimestamp([L('01'), L('02'), 'traceback line']), '2026-11-29T10:00:02.123456789Z');
  assert.equal(lastLogTimestamp([]), null);
  assert.equal(lastLogTimestamp(null), null);
  assert.equal(lastLogTimestamp(['a', 'b']), null);
});

test('the overlap is dropped, new lines are kept', () => {
  const shown = [L('01'), L('02'), L('03')];
  const replayed = createReplayFilter(shown);
  assert.equal(replayed(L('02')), true);
  assert.equal(replayed(L('03')), true);   // the very last shown line
  assert.equal(replayed(L('04')), false);  // written between the two requests
  assert.equal(replayed(L('05')), false);
});

test('filtering stops at the first new line, even if a later one looks old', () => {
  const replayed = createReplayFilter([L('05')]);
  assert.equal(replayed(L('06')), false);
  assert.equal(replayed(L('01')), false);  // out-of-order after the boundary: kept
});

test('nothing is dropped when nothing was shown', () => {
  const replayed = createReplayFilter([]);
  assert.equal(replayed(L('01')), false);
  assert.equal(createReplayFilter(null)(L('01')), false);
});

test('a line without a comparable timestamp is shown and ends the filtering', () => {
  const replayed = createReplayFilter([L('05')]);
  assert.equal(replayed('plain line, no timestamp'), false);
  assert.equal(replayed(L('01')), false);
  const other = createReplayFilter([L('05')]);
  assert.equal(other('2026-11-29T10:00:01.123Z short fraction'), false);   // other width
});
