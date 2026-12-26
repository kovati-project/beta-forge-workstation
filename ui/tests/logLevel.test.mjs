// Run with `npm test` (node --test, no extra dependencies).
// logLevelCases.json is also checked against the API's rule
// (loadout-manager/tests/test_log_level_cases.py).
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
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
