// The time limit for a short save (src/utils/saveLimit.js).
import assert from 'node:assert/strict';
import { beforeEach, test } from 'node:test';
import { errorNotice } from '../src/utils/apiErrors.js';
import { CHANGE_UNKNOWN, SAVE_TIMEOUT_MS, withSaveLimit } from '../src/utils/saveLimit.js';
import { assistantTestLimit } from '../src/utils/loadoutAPI.js';

beforeEach((t) => t.mock.timers.enable({ apis: ['setTimeout', 'Date'] }));

// A request that is answered only by giving it up, as fetch does.
const never = (signals) => (signal) => new Promise((_, reject) => {
  signals.push(signal);
  signal.addEventListener('abort', () => reject(signal.reason));
});

test('an answer and an error in time pass through, and the timer is cleared', async (t) => {
  const signals = [];
  assert.equal(await withSaveLimit(async (s) => { signals.push(s); return 'saved'; }), 'saved');
  const refused = new TypeError('Failed to fetch');
  await assert.rejects(withSaveLimit(async (s) => { signals.push(s); throw refused; }), (e) => e === refused);
  t.mock.timers.tick(10 * SAVE_TIMEOUT_MS);
  assert.deepEqual(signals.map((s) => s.aborted), [false, false]);
});

test('no answer rejects as unknown at the limit, after one call', async (t) => {
  const signals = [];
  const result = withSaveLimit(never(signals), 5000).catch((e) => e);
  t.mock.timers.tick(4999);
  assert.equal(signals[0].aborted, false);
  t.mock.timers.tick(1);
  const error = await result;
  assert.equal(error.unanswered, true);
  assert.equal(error.message, 'No answer from the server after 5 seconds. '
    + 'It is not known whether the change was made; the server may still be working on it.');
  assert.equal(errorNotice('saving it', error), `Not confirmed, saving it: ${error.message}`);
  assert.equal(signals.length, 1);
});

test('a caught abort does not pass for an answer', async (t) => {
  const result = withSaveLimit((signal) => never([])(signal).catch(() => null), 5000);
  t.mock.timers.tick(5000);
  await assert.rejects(result, { unanswered: true });
});

test('what is not known can be said for an action that is not a change', async (t) => {
  const result = withSaveLimit(never([]), 5000, 'The test gave no result.').catch((e) => e);
  t.mock.timers.tick(5000);
  const error = await result;
  assert.equal(error.unanswered, true);
  assert.equal(error.message, 'No answer from the server after 5 seconds. The test gave no result.');
  const change = withSaveLimit(never([]), 5000).catch((e) => e);
  t.mock.timers.tick(5000);
  assert.equal((await change).message, `No answer from the server after 5 seconds. ${CHANGE_UNKNOWN}`);
});

test('an assistant test has a minute, a Bedrock one its timeout and a margin', () => {
  assert.equal(assistantTestLimit('openai', 600), SAVE_TIMEOUT_MS);
  assert.equal(assistantTestLimit('anthropic'), SAVE_TIMEOUT_MS);
  assert.equal(assistantTestLimit('bedrock'), 135000);
  assert.equal(assistantTestLimit('bedrock', 300), 315000);
  assert.equal(assistantTestLimit('bedrock', 5), SAVE_TIMEOUT_MS);
});
