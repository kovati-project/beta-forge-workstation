// Run with `npm test` (node --test, no extra dependencies).
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { alpacaRowProblem } from '../src/utils/alpaca.js';

test('an empty input is a valid Alpaca row', () => {
  assert.equal(alpacaRowProblem({ instruction: 'Say hi', input: '', output: 'hi' }), null);
});

test('a missing field is reported by name', () => {
  assert.equal(alpacaRowProblem({ instruction: 'Say hi', output: 'hi' }), 'missing required fields (input)');
  assert.equal(alpacaRowProblem({ input: '' }), 'missing required fields (instruction, output)');
});

test('instruction and output must have text', () => {
  assert.match(alpacaRowProblem({ instruction: ' ', input: '', output: 'x' }), /must not be empty/);
  assert.match(alpacaRowProblem({ instruction: 'x', input: '', output: '' }), /must not be empty/);
});

test('non-objects are rejected', () => {
  assert.equal(alpacaRowProblem(null), 'not a JSON object');
  assert.equal(alpacaRowProblem(['a']), 'not a JSON object');
  assert.equal(alpacaRowProblem('row'), 'not a JSON object');
});
