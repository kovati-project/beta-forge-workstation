// Run with `npm test` (node --test, no extra dependencies).
import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  MAX_LINES,
  appendLines,
  compileGrep,
  filterLines,
  getLogLevel,
  highlightParts,
  reconnectDelay,
} from '../src/utils/logView.js';
import { createReplayFilter } from '../src/utils/logTail.js';

const L = (s, text = 'x') => `2026-11-29T10:00:${s}.123456789Z ${text}`;
const mk = (...texts) => texts.map((text, id) => ({ id, text }));

test('levels are read from the line', () => {
  assert.equal(getLogLevel('2026 ERROR boom'), 'ERROR');
  assert.equal(getLogLevel('x warning: slow'), 'WARN');
  assert.equal(getLogLevel('INFO started'), 'INFO');
  assert.equal(getLogLevel('just text'), 'DEBUG');
});

test('a half-typed regex does not throw and matches literally', () => {
  assert.equal(compileGrep(''), null);
  const re = compileGrep('(');
  assert.ok(re.test('a ( b'));
  assert.ok(!re.test('abc'));
  assert.ok(compileGrep('err.r').test('ERROR'));
});

test('filtering by level and grep', () => {
  const lines = mk('INFO a', 'ERROR b', 'WARN c', 'plain d');
  assert.equal(filterLines(lines, 'ALL', null).length, 4);
  assert.deepEqual(filterLines(lines, 'ERROR', null).map((l) => l.text), ['ERROR b']);
  assert.deepEqual(filterLines(lines, 'ALL', compileGrep('PLAIN')).map((l) => l.text), ['plain d']);
  assert.deepEqual(filterLines(lines, 'INFO', compileGrep('b')), []);
});

test('highlight splits into runs and never produces markup', () => {
  const html = '<img src=x onerror=alert(1)> ok';
  assert.deepEqual(highlightParts(html, null), [{ text: html, match: false }]);
  assert.deepEqual(highlightParts('a ok b OK', compileGrep('ok')), [
    { text: 'a ', match: false },
    { text: 'ok', match: true },
    { text: ' b ', match: false },
    { text: 'OK', match: true },
  ]);
  const parts = highlightParts(html, compileGrep('img'));
  assert.equal(parts.map((p) => p.text).join(''), html);
});

test('a pattern that can match nothing terminates', () => {
  assert.deepEqual(highlightParts('abc', compileGrep('x*')), [{ text: 'abc', match: false }]);
  assert.equal(highlightParts('', compileGrep('a')).length, 1);
});

test('lines are appended with rising ids and capped to the newest', () => {
  let r = appendLines([], ['a', 'b'], 0, 3);
  assert.deepEqual(r.lines, mk('a', 'b'));
  r = appendLines(r.lines, ['c', 'd'], r.nextId, 3);
  assert.deepEqual(r.lines.map((l) => l.text), ['b', 'c', 'd']);
  assert.deepEqual(r.lines.map((l) => l.id), [1, 2, 3]);
  assert.equal(r.nextId, 4);
  const same = appendLines(r.lines, [], r.nextId, 3);
  assert.equal(same.lines, r.lines);
  assert.ok(MAX_LINES >= 200);
});

test('plain text stream lines are used as they are (the stream is not JSON)', () => {
  // What the backend sends: `data: <docker line>` with the timestamp first.
  const event = L('05', '{"not": "a log event"} INFO hello');
  const r = appendLines([], [event], 0);
  assert.equal(r.lines[0].text, event);
});

test('a reconnect replay is dropped by timestamp and new lines are kept', () => {
  const shown = [L('01'), L('02'), L('03')];
  const isReplay = createReplayFilter(shown);
  // the stream re-sends its tail, then goes on
  assert.equal(isReplay(L('02')), true);
  assert.equal(isReplay(L('03')), true);
  assert.equal(isReplay(L('04')), false);
  assert.equal(isReplay(L('03', 'late but after the first new line')), false);
});

test('reconnect delay backs off to 30 seconds', () => {
  assert.deepEqual([0, 1, 2, 3, 4, 5, 20].map(reconnectDelay), [2000, 4000, 8000, 16000, 30000, 30000, 30000]);
});
