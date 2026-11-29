// Run with `npm test`. The Resources and Setup API helpers show the server's
// `detail` for a failed request instead of a fixed string.

/* global console */
import assert from 'node:assert/strict';
import { test } from 'node:test';

// Imported for the side-effect-free helpers only; fetch is stubbed per test.
import {
  deleteStorageFile, deleteVectorCollection, reEmbedCollection, activateVllmModel,
} from '../src/utils/resourcesAPI.js';
import { setupAPI } from '../src/utils/setupAPI.js';

function stubFetch(status, body) {
  globalThis.fetch = async () => ({
    ok: status >= 200 && status < 300,
    status,
    json: async () => {
      if (body === undefined) throw new Error('not json');
      return body;
    },
  });
}

const quiet = () => { const orig = console.error; console.error = () => {}; return () => { console.error = orig; }; };

test('delete file shows the server detail', async () => {
  const restore = quiet();
  stubFetch(403, { detail: 'Path is outside the managed data roots' });
  await assert.rejects(deleteStorageFile('/etc/passwd'), { message: 'Path is outside the managed data roots' });
  restore();
});

test('delete collection shows the server detail, with a status fallback', async () => {
  const restore = quiet();
  stubFetch(409, { detail: 'Collection is in use by open-webui' });
  await assert.rejects(deleteVectorCollection('docs'), { message: 'Collection is in use by open-webui' });
  stubFetch(502, undefined);
  await assert.rejects(deleteVectorCollection('docs'), { message: 'Failed to delete collection (HTTP 502)' });
  restore();
});

test('re-embed shows the server detail', async () => {
  const restore = quiet();
  stubFetch(503, { detail: 'Embedding service is not running' });
  await assert.rejects(reEmbedCollection('docs'), { message: 'Embedding service is not running' });
  restore();
});

test('a validation error array is flattened, not printed as [object Object]', async () => {
  stubFetch(422, { detail: [{ loc: ['body', 'slot'], msg: 'field required' }] });
  await assert.rejects(activateVllmModel(undefined, 'm'), { message: 'slot: field required' });
});

test('setup network throws the 400 detail instead of returning it as data', async () => {
  stubFetch(400, { detail: 'jumpbox_ip must be a valid IP address' });
  await assert.rejects(setupAPI.setupNetwork('nope', true), { message: 'jumpbox_ip must be a valid IP address' });
});

test('setup network returns the body on success', async () => {
  stubFetch(200, { wireguard_pubkey: 'abc=' });
  assert.deepEqual(await setupAPI.setupNetwork('', true), { wireguard_pubkey: 'abc=' });
});
