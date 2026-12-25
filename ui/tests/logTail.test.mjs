// Run with `npm test` (node --test, no extra dependencies).
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { MAX_GREP_PATTERN, appendLines, compileGrep, createReplayFilter, lastLogTimestamp, logTimestamp, reconnectDelay, splitMatches } from '../src/utils/logTail.js';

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

test('the grep filter is a regex when valid and literal text when it is not', () => {
  assert.equal(compileGrep(''), null);
  assert.ok('step 7 ERROR'.search(compileGrep('/error|warn/')) >= 0);
  // "(" alone is not a regular expression: it must not throw, and matches itself
  const literal = compileGrep('foo(');
  assert.ok('call foo( now'.search(literal) >= 0);
  assert.equal('call foo now'.search(literal), -1);
  assert.ok('a [b'.search(compileGrep('[b')) >= 0);
});

test('matches are split out for highlighting, with the text untouched', () => {
  assert.deepEqual(splitMatches('a <b> a', compileGrep('a')), [
    { text: 'a', match: true }, { text: ' <b> ', match: false }, { text: 'a', match: true },
  ]);
  assert.deepEqual(splitMatches('<img src=x onerror=alert(1)>', null), [
    { text: '<img src=x onerror=alert(1)>', match: false },
  ]);
  // an empty match (a*) must not loop forever
  assert.ok(splitMatches('bbb', compileGrep('a*')).length >= 1);
});

test('reconnect delay backs off to 30 seconds', () => {
  assert.deepEqual([0, 1, 2, 3, 4, 5, 20].map(reconnectDelay), [2000, 4000, 8000, 16000, 30000, 30000, 30000]);
  assert.equal(reconnectDelay(-1), 2000);
});

test('the grep filter is literal unless written as /regex/, and refuses catastrophic patterns (#287)', () => {
  assert.equal('step 7 ERROR'.search(compileGrep('error|warn')), -1);   // literal "error|warn"
  assert.ok('a error|warn b'.search(compileGrep('error|warn')) >= 0);
  assert.ok('step 7 ERROR'.search(compileGrep('/error|warn/')) >= 0);
  assert.ok('step 12'.search(compileGrep('/step 1[0-9]/')) >= 0);
  // nested quantifiers are taken literally: matching them must stay fast
  const evil = compileGrep('/(a+)+$/');
  const start = Date.now();
  assert.equal(`${'a'.repeat(40)}!`.search(evil), -1);
  assert.ok(Date.now() - start < 100);
  assert.ok('x /(a+)+$/ y'.search(evil) >= 0);
  assert.equal(compileGrep(`/${'a'.repeat(MAX_GREP_PATTERN + 1)}/`).source.startsWith('\\/'), true);
});

test('appendLines numbers lines so each keeps its key as the window slides', () => {
  let win = appendLines([], ['a', 'b'], 3);
  assert.deepEqual(win, [{ seq: 0, text: 'a' }, { seq: 1, text: 'b' }]);
  win = appendLines(win, ['c', 'd'], 3);
  assert.deepEqual(win, [{ seq: 1, text: 'b' }, { seq: 2, text: 'c' }, { seq: 3, text: 'd' }]);
});
