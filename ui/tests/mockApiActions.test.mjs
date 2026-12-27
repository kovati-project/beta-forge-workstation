// The mock API (tools/mock-api) answers the actions the UI can take as the real
// API does, so that a successful one does not end in "Not Found" in the preview.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createMockApi } from '../tools/mock-api/index.js';
import { ADMIN_ONLY } from '../tools/mock-api/refusals.js';

async function send(api, method, url, body) {
  const out = await api.handle(method, url, body === undefined ? undefined : JSON.stringify(body));
  return { status: out.status, body: JSON.parse(out.text) };
}

const lines = async (api, url) => (await api.handle('POST', url)).text
  .split('\n\n').filter(Boolean).map((l) => l.replace(/^data: /, ''));

const message = (res, status, text) => {
  assert.equal(res.status, status, JSON.stringify(res.body));
  assert.equal(res.body.detail.message, text);
};

test('a user is created with its groups and can then be edited', async () => {
  const api = createMockApi();
  const made = await send(api, 'POST', '/api/admin/users',
    { username: 'bob', email: 'bob@example.org', password: 'x', groups: ['users', 'g1'] });
  assert.equal(made.status, 200);
  assert.deepEqual(made.body, {
    pk: 3, username: 'bob', name: 'bob', email: 'bob@example.org', type: 'internal', is_active: true,
    last_login: null, group_names: ['authentik Admins', 'users'], is_superuser: true,
  });
  const saved = await send(api, 'PATCH', '/api/admin/users/3', { name: 'Bo', groups: [] });
  assert.deepEqual(saved.body, { ...made.body, name: 'Bo', group_names: [], is_superuser: false });
  const guest = await send(api, 'PATCH', '/api/admin/users/2', { is_active: false });
  assert.deepEqual([guest.body.username, guest.body.is_active], ['guest', false]);
  // as delete and promote, neither changes the list
  assert.equal((await send(api, 'GET', '/api/admin/users')).body.count, 2);
});

test('a second edit of a listed user keeps the first', async () => {
  const api = createMockApi();
  await send(api, 'PATCH', '/api/admin/users/2', { name: 'G2' });
  const { body } = await send(api, 'PATCH', '/api/admin/users/2', { is_active: false });
  assert.deepEqual([body.name, body.is_active], ['G2', false]);
  // and a user created afterwards gets a pk of its own
  const made = await send(api, 'POST', '/api/admin/users', { username: 'c', email: 'c@b', password: 'x' });
  assert.equal(made.body.pk, 3);
});

test('creating and editing a user refuse as the API does', async () => {
  const api = createMockApi();
  message(await send(api, 'POST', '/api/admin/users', { username: 'a', email: 'a@b' }), 422, 'password: Field required');
  message(await send(api, 'POST', '/api/admin/users', { username: 'a', email: 'a@b', password: 'x', groups: ['nope'] }),
    400, 'Unknown Authentik group(s): nope');
  message(await send(api, 'PATCH', '/api/admin/users/2', {}), 400, 'No fields to update');
  message(await send(api, 'PATCH', '/api/admin/users/99', { name: 'x' }), 404, 'User 99 not found');
  const user = createMockApi({ role: 'user' });
  message(await send(user, 'POST', '/api/admin/users', {}), 403, ADMIN_ONLY);
  const down = createMockApi({ mode: 'unavailable' });
  assert.equal((await send(down, 'PATCH', '/api/admin/users/2', { name: 'x' })).status, 503);
});

test('rotating all secrets rotates the rotatable ones and skips the rest', async () => {
  const { body } = await send(createMockApi(), 'POST', '/api/secrets/rotate-all');
  assert.equal(body.status, 'rotated');
  assert.deepEqual(body.rotated, ['LANGFUSE_DB_PASSWORD', 'MCP_AUTH_TOKEN']);
  assert.equal(body.total, 2);
  assert.deepEqual(body.skipped, [{ key: 'GF_ADMIN_PASSWORD', reason: 'Grafana applies this only on first start; change the password in Grafana (grafana cli admin reset-admin-password) instead.' }]);
  assert.deepEqual(body.services.map((s) => s.service), body.affects);
  assert.deepEqual(body.affects, ['langfuse', 'mcp-fetch', 'mcp-code-exec', 'mcp-filesystem', 'mcp-browser', 'open-webui']);
});

test('a rollback answers for a service with a previous image, else the API\'s refusal', async () => {
  const api = createMockApi();
  assert.deepEqual((await send(api, 'POST', '/api/stack/rollback/prometheus')).body, {
    status: 'rolled back', service: 'prometheus', compose_file: 'compose.monitoring.yml', compose_service: 'prometheus',
    image: 'prom/prometheus:v3.15.0', image_id: 'sha256:cccccccccccc3333', verified: true,
  });
  message(await send(api, 'POST', '/api/stack/rollback/nosuch'), 404, 'Service nosuch not found');
  assert.equal((await send(api, 'POST', '/api/stack/rollback/vllm-4gpu')).status, 409);
  message(await send(api, 'POST', '/api/stack/rollback/qdrant'), 409,
    'qdrant holds a database, so it is not rolled back here.');
  assert.match((await send(api, 'POST', '/api/stack/rollback/searxng')).body.detail.message,
    /^No previous image is recorded for searxng \(compose\.webui\.yml:searxng\): /);
  // no compose file known: none is named
  assert.match((await send(api, 'POST', '/api/stack/rollback/n8n')).body.detail.message,
    /^No previous image is recorded for n8n: /);
});

test('speech is transcribed and synthesized, and refused as the API does', async () => {
  const api = createMockApi();
  assert.equal(typeof (await send(api, 'POST', '/api/voice/transcribe')).body.text, 'string');
  const wav = await api.fetch('/api/voice/synthesize', { method: 'POST', body: JSON.stringify({ text: 'hi' }) });
  assert.equal(wav.headers.get('content-type'), 'audio/wav');
  const bytes = new Uint8Array(await wav.arrayBuffer());
  assert.equal(String.fromCharCode(...bytes.subarray(0, 4)), 'RIFF');
  assert.equal(new DataView(bytes.buffer).getUint32(4, true), bytes.length - 8);
  message(await send(api, 'POST', '/api/voice/synthesize', { text: ' ' }), 400, 'text must not be empty');
  assert.match((await send(createMockApi({ activeProfile: null }), 'POST', '/api/voice/transcribe')).body.detail.message,
    /^Whisper unavailable: /);
  const down = createMockApi({ mode: 'unavailable' });
  message(await send(down, 'POST', '/api/voice/transcribe'), 502, 'Whisper unreachable');
});

test('the setup streams end with the lines the wizard looks for', async () => {
  const api = createMockApi();
  const pull = await lines(api, '/api/setup/provision');
  assert.equal(pull.at(-1), '✓ All images provisioned');
  assert.equal(pull.at(-2), 'Progress: 12/12');
  const checks = await lines(api, '/api/setup/validate');
  assert.deepEqual(checks.slice(-2), ['Progress: 9/9', '✓ Validation complete']);
  const down = createMockApi({ mode: 'unavailable' });
  assert.match((await lines(down, '/api/setup/provision')).at(-1), /^✗ 12 of 12 stacks failed to pull: /);
  assert.equal((await lines(down, '/api/setup/validate')).at(-1), '✗ Validation failed: 4 of 5 checks failed');
});
