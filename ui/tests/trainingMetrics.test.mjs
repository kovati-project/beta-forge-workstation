// #288: training metrics come from every shown log line, not just the last one;
// custom loadout names follow the server's rule.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { currentEpoch, parseTrainingMetrics } from '../src/utils/trainingMetrics.js';
import { LOADOUT_NAME_RE, loadoutNameProblem } from '../src/utils/loadoutName.js';

test('nothing reported yet is null, not a made-up number', () => {
  assert.deepEqual(parseTrainingMetrics([]), {
    step: null, totalSteps: null, loss: null, gradNorm: null, eta: null,
  });
  assert.equal(currentEpoch(parseTrainingMetrics([]), 3), null);
});

test('each metric is the latest any line reports', () => {
  const m = parseTrainingMetrics([
    'step 10/100 loss: 2.0 grad_norm: 1.1 ETA 3h 0m',
    'step 20/100 loss: 1.5',
    'Saving checkpoint-20',
    'warning: something',
  ]);
  assert.equal(m.step, 20);
  assert.equal(m.totalSteps, 100);
  assert.equal(m.loss, 1.5);
  assert.equal(m.gradNorm, 1.1);
  assert.equal(m.eta, '3h 0m');
});

test('the epoch follows the steps and stays within 1..epochs', () => {
  assert.equal(currentEpoch({ step: 0, totalSteps: 90 }, 3), 1);
  assert.equal(currentEpoch({ step: 30, totalSteps: 90 }, 3), 1);
  assert.equal(currentEpoch({ step: 31, totalSteps: 90 }, 3), 2);
  assert.equal(currentEpoch({ step: 90, totalSteps: 90 }, 3), 3);
  assert.equal(currentEpoch({ step: 95, totalSteps: 90 }, 3), 3);
});

test('loadout names: the same rule as custom_loadouts.NAME_RE', () => {
  for (const ok of ['abc', 'my-coder-2', 'a'.repeat(48), '0ab']) {
    assert.ok(LOADOUT_NAME_RE.test(ok), ok);
    assert.equal(loadoutNameProblem(ok), null, ok);
  }
  for (const bad of ['ab', 'a'.repeat(49), 'my_coder', 'My-coder', '-ab', 'ab-', 'a b c']) {
    assert.ok(!LOADOUT_NAME_RE.test(bad), bad);
    assert.ok(loadoutNameProblem(bad), bad);
  }
  assert.equal(loadoutNameProblem(''), null);
});
