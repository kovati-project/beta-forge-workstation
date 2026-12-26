// Run with `npm test` (node --test, no extra dependencies).
// logLevelCases.json is also checked against the API's rule
// (loadout-manager/tests/test_log_level_cases.py).
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import process from 'node:process';
import { test } from 'node:test';
import { URL } from 'node:url';

import { logLevel, viewerLevel } from '../src/utils/logLevel.js';

const { cases } = JSON.parse(readFileSync(new URL('./logLevelCases.json', import.meta.url), 'utf-8'));

test('the level of each shared case is the one the API gives', () => {
  const wrong = cases.filter(([line, level]) => logLevel(line) !== level)
    .map(([line, level]) => `${JSON.stringify(line)}: ${logLevel(line)}, API says ${level}`);
  assert.deepEqual(wrong, []);
});

test('the shared cases include the false positives of the old substring match', () => {
  const lines = cases.map(([line]) => line);
  for (const line of ['no errors found', 'error_count=0']) assert.ok(lines.includes(line), line);
});

test('the viewer groups the levels under its four buttons', () => {
  assert.equal(viewerLevel('CRITICAL disk full'), 'ERROR');
  assert.equal(viewerLevel('FATAL x'), 'ERROR');
  assert.equal(viewerLevel('level=error msg=x'), 'ERROR');
  assert.equal(viewerLevel('WARNING x'), 'WARN');
  assert.equal(viewerLevel('WARN x'), 'WARN');
  assert.equal(viewerLevel('INFO x'), 'INFO');
  assert.equal(viewerLevel('DEBUG x'), 'DEBUG');
  assert.equal(viewerLevel('no errors found'), 'DEBUG');
  assert.equal(viewerLevel('error_count=0'), 'DEBUG');
  assert.equal(viewerLevel(undefined), 'DEBUG');
});

// As loadout-manager/tests/linear_time.py: the growth of the time, not the
// seconds. An input 8 times longer takes a linear rule about 8 times as long.
const cpu = (line) => {
  const start = process.cpuUsage();
  let calls = 0;
  let spent = 0;
  while (spent < 50_000) {
    logLevel(line);
    calls += 1;
    const used = process.cpuUsage(start);
    spent = used.user + used.system;
  }
  return spent / calls;
};

test('a long line is read in linear time', () => {
  const long = 1_000_000;
  const inputs = [ // [start, repeated unit, end], nearly matching each pattern
    ['{', '"level" ', ''], ['{"level":', ' ', 'x'], ['{', '"lvl":"', ''], ['', '?level= level= ', ''],
    ['', '[error] 1#', ''], ['[error] ', '1', '#x'], ['1:M 1 Dec 2026 ', '0.:', 'x'], ['', 'A', ' x'],
    ['', 'a.', 'x'], ['', 'Error', 'x'], ['', '_', 'x'], ['(', 'a', ' pid=x'], ["thread '", 'a', ''],
  ];
  for (const [start, unit, end] of inputs) {
    const line = (size) => start + unit.repeat(size / unit.length) + end;
    const short = cpu(line(long / 8));
    const full = cpu(line(long));
    assert.ok(full < 20 * Math.max(short, 1000), `${start}${unit}...: ${short} us, then ${full} us`);
  }
});
