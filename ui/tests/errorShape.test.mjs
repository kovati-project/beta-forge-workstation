// Run with `npm test`. The API's one error body (#289) is
//   {"detail": {"message": "...", "errors": [...]?}}
// and the routes that report on another service answer 503 instead of 200
// {available: false}. The helpers read both that and an older server's shapes.

/* global console */
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { errorDetail, formatDetail, unavailableFrom } from '../src/utils/apiErrors.js';
import { getContainerMetrics, getGPUHistory, getTraces } from '../src/utils/monitorAPI.js';
import { createLoadout } from '../src/utils/loadoutAPI.js';
import { getAPIKeys } from '../src/utils/exposeAPI.js';

function response(status, body) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => {
      if (body === undefined) throw new Error('not json');
      return body;
    },
  };
}

function stubFetch(status, body) {
  globalThis.fetch = async () => response(status, body);
}

const quiet = () => { const orig = console.error; console.error = () => {}; return () => { console.error = orig; }; };

test('formatDetail reads the new object, an old string and an old validation array', () => {
  assert.equal(formatDetail({ message: 'Qdrant unavailable' }), 'Qdrant unavailable');
  assert.equal(formatDetail('Qdrant unavailable'), 'Qdrant unavailable');
  assert.equal(formatDetail([{ loc: ['body', 'slot'], msg: 'field required' }]), 'slot: field required');
  // errors without a message: the list is the text
  assert.equal(formatDetail({ errors: [{ loc: ['query', 'n'], msg: 'bad' }] }), 'n: bad');
  assert.equal(formatDetail(undefined), null);
});

test('errorDetail gives the message of either shape, else the fallback', async () => {
  assert.equal(await errorDetail(response(409, { detail: { message: 'busy' } }), 'x'), 'busy');
  assert.equal(await errorDetail(response(409, { detail: 'busy' }), 'x'), 'busy');
  assert.equal(await errorDetail(response(502, undefined), 'fallback'), 'fallback');
});

test('unavailableFrom turns only a 503 into {available: false, reason}', async () => {
  assert.deepEqual(
    await unavailableFrom(response(503, { detail: { message: 'Prometheus timed out' } }), { traces: [] }),
    { traces: [], available: false, reason: 'Prometheus timed out' },
  );
  assert.equal(await unavailableFrom(response(500, { detail: { message: 'x' } })), null);
});

test('container metrics: a 503 reads as unavailable with the API message', async () => {
  stubFetch(503, { detail: { message: 'Prometheus could not be queried for container metrics (ConnectError)' } });
  assert.deepEqual(await getContainerMetrics(), {
    available: false, reason: 'Prometheus could not be queried for container metrics (ConnectError)',
  });
  // an older server's 200 {available: false} still passes through
  stubFetch(200, { available: false, reason: 'old' });
  assert.deepEqual(await getContainerMetrics(), { available: false, reason: 'old' });
});

test('history and traces: a 503 reads as unavailable with the API message', async () => {
  stubFetch(503, { detail: { message: 'Prometheus has no GPU data for the last 1h' } });
  assert.deepEqual(await getGPUHistory('1h'),
    { available: false, reason: 'Prometheus has no GPU data for the last 1h' });
  stubFetch(503, { detail: { message: 'Langfuse is unreachable' } });
  assert.deepEqual(await getTraces({}), { traces: [], available: false, reason: 'Langfuse is unreachable' });
});

test('loadout errors: a list of problems one per line, a message otherwise', async () => {
  stubFetch(422, { detail: { message: 'Invalid loadout', errors: ['services: required', 'gpus: too many'] } });
  await assert.rejects(createLoadout('x', {}), { message: 'services: required\ngpus: too many' });
  stubFetch(409, { detail: { message: "A loadout named 'x' already exists" } });
  await assert.rejects(createLoadout('x', {}), { message: "A loadout named 'x' already exists" });
  stubFetch(409, { detail: "A loadout named 'x' already exists" });
  await assert.rejects(createLoadout('x', {}), { message: "A loadout named 'x' already exists" });
  stubFetch(422, { detail: { message: 'name: Field required', errors: [{ loc: ['body', 'name'], msg: 'Field required' }] } });
  await assert.rejects(createLoadout('x', {}), { message: 'name: Field required' });
});

test('API keys: the message of the new shape is shown, not [object Object]', async () => {
  const restore = quiet();
  stubFetch(401, { detail: { message: 'Authentication required' } });
  assert.deepEqual(await getAPIKeys(), { keys: [], error: 'Authentication required' });
  restore();
});
