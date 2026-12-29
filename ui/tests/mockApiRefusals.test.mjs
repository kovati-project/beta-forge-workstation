// The mock API (tools/mock-api) refuses like the real one: an unknown name is a
// 404, and the 4xx of the real handlers come with their status and message, in
// the API's one error shape {"detail": {"message", "errors"?, ...}}.
// loadout-manager/tests/test_mock_api_refusals.py compares some of these with
// the real API's answers.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createMockApi } from '../tools/mock-api/index.js';
import { ADMIN_ONLY } from '../tools/mock-api/refusals.js';

async function send(api, method, url, body) {
  const out = await api.handle(method, url, body === undefined ? undefined : JSON.stringify(body));
  return { status: out.status, body: JSON.parse(out.text) };
}

// Status and the whole error body: only `message` (and `errors`, `code` where given).
function refused(res, status, message, extra = {}) {
  assert.equal(res.status, status, JSON.stringify(res.body));
  assert.deepEqual(Object.keys(res.body), ['detail']);
  assert.deepEqual(res.body.detail, { message, ...extra });
}

test('an unknown service is a 404 on start, stop, logs and the log stream', async () => {
  const api = createMockApi();
  for (const [method, url] of [
    ['POST', '/api/services/nosuch/start'], ['POST', '/api/services/nosuch/stop'],
    ['GET', '/api/services/nosuch/logs'], ['GET', '/api/services/nosuch/logs/stream'],
  ]) {
    refused(await send(api, method, url), 404, 'Service nosuch not found');
  }
  assert.deepEqual(api.unmocked, []);
});

test('an unknown service is a 404 on restart, by compose or container name', async () => {
  const api = createMockApi();
  refused(await send(api, 'POST', '/api/operations/restart-service', { service: 'nosuch' }),
    404, "'nosuch' is not a service in the compose files");
  refused(await send(api, 'POST', '/api/operations/restart-service', {}), 400, 'service is required');
  // the container name, which the Tools page sends
  assert.equal((await send(api, 'POST', '/api/operations/restart-service', { service: 'searxng' })).status, 200);
});

test('an unknown loadout is a 404', async () => {
  refused(await send(createMockApi(), 'POST', '/activate/nosuch'), 404, "Profile 'nosuch' not found");
});

test('a GPU service outside the active loadout is refused a start and a stop (409)', async () => {
  const api = createMockApi();
  const text = 'vllm-pair-a uses GPUs and is only managed through loadouts (active profile: inference-4gpu). '
    + 'Activate a loadout that includes it with POST /activate/<profile> (inference-pair-a).';
  refused(await send(api, 'POST', '/api/services/vllm-pair-a/start'), 409, text);
  refused(await send(api, 'POST', '/api/services/vllm-pair-a/stop'), 409, text);
  // no loadout has it
  refused(await send(api, 'POST', '/api/services/jupyterlab/start'), 409,
    'jupyterlab uses GPUs and is only managed through loadouts (active profile: inference-4gpu). '
    + 'Use POST /activate/<profile>.');
  // a loadout data.js does not list still owns it
  refused(await send(api, 'POST', '/api/services/axolotl/start'), 409,
    'axolotl uses GPUs and is only managed through loadouts (active profile: inference-4gpu). '
    + 'Activate a loadout that includes it with POST /activate/<profile> (training-lora-text).');
  // one of the active loadout is allowed, and so is a GPU service of another loadout once that is active
  assert.equal((await send(api, 'POST', '/api/services/vllm-4gpu/stop')).status, 200);
  const pairA = createMockApi({ activeProfile: 'inference-pair-a' });
  assert.equal((await send(pairA, 'POST', '/api/services/vllm-pair-a/start')).status, 200);
  refused(await send(pairA, 'POST', '/api/services/vllm-4gpu/start'), 409,
    'vllm-4gpu uses GPUs and is only managed through loadouts (active profile: inference-pair-a). '
    + 'Activate a loadout that includes it with POST /activate/<profile> (inference-4gpu, inference-4gpu-large).');
  const none = createMockApi({ activeProfile: null });
  refused(await send(none, 'POST', '/api/services/vllm-4gpu/start'), 409,
    'vllm-4gpu uses GPUs and is only managed through loadouts (no active profile). '
    + 'Activate a loadout that includes it with POST /activate/<profile> (inference-4gpu, inference-4gpu-large).');
});

test('the activeProfile option is what GET /status and GET /api/services report', async () => {
  const api = createMockApi({ activeProfile: 'inference-pair-a' });
  const status = (await send(api, 'GET', '/status')).body;
  assert.equal(status.active_profile, 'inference-pair-a');
  assert.deepEqual(status.running_services, ['vllm-pair-a', 'vllm-embed']);
  const services = (await send(api, 'GET', '/api/services')).body;
  assert.equal(services['vllm-pair-a'].managed_by_loadout, 'inference-pair-a');
  assert.equal(services['vllm-4gpu'].managed_by_loadout, null);
  assert.deepEqual(Object.entries((await send(api, 'GET', '/loadouts')).body).filter(([, p]) => p.active).map(([n]) => n),
    ['inference-pair-a']);
  // GPU 0 and 3 are pair-a's (exclusive), 1 is claimed by vllm-embed, 2 by nobody
  assert.deepEqual(status.gpus.map((g) => [g.claimed_by_profile, g.active_service, g.service_type]),
    [['inference-pair-a', 'vllm-pair-a', 'inference'], ['inference-pair-a', 'vllm-embed', 'inference'],
      [null, null, null], ['inference-pair-a', 'vllm-pair-a', 'inference']]);
  assert.throws(() => createMockApi({ activeProfile: 'nosuch' }), /unknown loadout/);
});

test('a GPU service is refused a restart, pointing at its loadout', async () => {
  const restart = (api, service) => send(api, 'POST', '/api/operations/restart-service', { service });
  refused(await restart(createMockApi(), 'vllm-pair-a'), 409,
    'vllm-pair-a is a GPU service, owned by the active loadout; restarting it on its own can contend '
    + 'for VRAM. Activate one of: inference-pair-a.');
  refused(await restart(createMockApi(), 'vllm-4gpu'), 409,
    'vllm-4gpu is a GPU service, owned by the active loadout; restarting it on its own can contend '
    + 'for VRAM. The loadout inference-4gpu is active: stop it and activate it again.');
  refused(await restart(createMockApi(), 'loadout-manager'), 409,
    'loadout-manager cannot recreate itself from the API (the container would be removed with the '
    + 'request). On the host: docker compose -f docker/compose.loadout.yml up -d --force-recreate loadout-manager');
});

test('an opted-out service (DISABLED_SERVICES) is refused a start and a restart, and says so in the list', async () => {
  const api = createMockApi({ disabledServices: ['openhands'] });
  const reason = 'openhands is listed in DISABLED_SERVICES in docker/.env, so this host does not start it';
  refused(await send(api, 'POST', '/api/services/openhands/start'), 409, `${reason}.`);
  refused(await send(api, 'POST', '/api/operations/restart-service', { service: 'openhands' }), 409, `${reason}.`);
  // stopping is always allowed
  assert.equal((await send(api, 'POST', '/api/services/openhands/stop')).status, 200);
  const services = (await send(api, 'GET', '/api/services')).body;
  assert.equal(services.openhands.disabled_reason, reason);
  assert.equal(services.searxng.disabled_reason, null);
});

test('log-only and system services are refused (409)', async () => {
  const api = createMockApi();
  refused(await send(api, 'POST', '/api/services/dify-web/start'), 409,
    'dify-web cannot be started or stopped here: one container of Dify; starting or stopping it alone '
    + 'leaves Dify half up.');
  refused(await send(api, 'POST', '/api/services/open-webui/stop'), 409,
    'open-webui is a system service the platform depends on, so it is not stopped from here. Restart it '
    + 'on the Operations page, or stop it on the host with docker compose.');
});

test('a second switch while one runs is busy (409, code busy)', async () => {
  const api = createMockApi({ holdSwitch: true });
  assert.equal((await send(api, 'GET', '/status')).body.switching, false);
  assert.equal((await send(api, 'POST', '/activate/inference-pair-a')).status, 200);
  assert.equal(api.switching, true);
  assert.equal((await send(api, 'GET', '/status')).body.switching, true);
  refused(await send(api, 'POST', '/activate/image-studio'), 409, 'Profile switch already in progress', { code: 'busy' });
  refused(await send(api, 'POST', '/stop'), 409, 'Profile switch in progress', { code: 'busy' });
  // a GPU service of the active loadout waits for the switch too
  refused(await send(api, 'POST', '/api/services/vllm-4gpu/stop'), 409,
    'A loadout switch or stop is in progress; retry when it finishes', { code: 'busy' });
  // still 404 for a name no loadout has
  refused(await send(api, 'POST', '/activate/nosuch'), 404, "Profile 'nosuch' not found");
  api.setSwitching(false);
  assert.equal((await send(api, 'POST', '/activate/image-studio')).status, 200);
  // without holdSwitch a switch ends at once
  const quick = createMockApi();
  assert.equal((await send(quick, 'POST', '/activate/inference-pair-a')).status, 200);
  assert.equal((await send(quick, 'POST', '/activate/inference-4gpu')).status, 200);
});

test('an out-of-range or non-integer limit is FastAPI\'s 422 with the errors list (#720)', async () => {
  const api = createMockApi();
  refused(await send(api, 'GET', '/api/operations/logs?limit=501'), 422,
    'limit: Input should be less than or equal to 500',
    { errors: [{ loc: ['query', 'limit'], msg: 'Input should be less than or equal to 500', type: 'less_than_equal' }] });
  refused(await send(api, 'GET', '/api/admin/auth-logs?limit=0'), 422,
    'limit: Input should be greater than or equal to 1',
    { errors: [{ loc: ['query', 'limit'], msg: 'Input should be greater than or equal to 1', type: 'greater_than_equal' }] });
  refused(await send(api, 'GET', '/api/backup/history?n=x'), 422,
    'n: Input should be a valid integer, unable to parse string as an integer',
    { errors: [{ loc: ['query', 'n'], msg: 'Input should be a valid integer, unable to parse string as an integer', type: 'int_parsing' }] });
  for (const url of ['/api/operations/logs?limit=500', '/api/admin/auth-logs?limit=1', '/api/models/hf/search?q=x&limit=50',
    '/api/backup/job?n=0', '/api/traces?limit=500&page=1']) {
    assert.equal((await send(api, 'GET', url)).status, 200, url);
  }
  // a service's log lines are the handler's own 400
  refused(await send(api, 'GET', '/api/services/vllm-4gpu/logs?n=20001'), 400, 'n must be between 1 and 20000');
});

test('the trace filters Langfuse does not have are 400; empty ones ask for nothing', async () => {
  const api = createMockApi();
  const message = "The model and status filters are not supported: Langfuse's traces have neither. "
    + 'Filter with name=<the exact trace name> instead.';
  refused(await send(api, 'GET', '/api/traces?model=qwen'), 400, message);
  refused(await send(api, 'GET', '/api/traces?status=error&name=chat'), 400, message);
  assert.equal((await send(api, 'GET', '/api/traces?model=&status=&name=chat')).status, 200);
});

test('models, buckets and collections the API does not have are 404', async () => {
  const api = createMockApi();
  refused(await send(api, 'POST', '/api/models/vllm/activate', { slot: 'pair-a', model: 'nosuch' }),
    404, 'Model directory not found: nosuch');
  refused(await send(api, 'POST', '/api/models/vllm/activate', { slot: 'pair-c', model: 'qwen3.8-27b' }),
    400, 'Unknown slot: pair-c');
  assert.equal((await send(api, 'POST', '/api/models/vllm/activate', { slot: 'pair-b', model: 'qwen3.8-27b' })).status, 200);
  refused(await send(api, 'DELETE', '/api/models/vllm/incomplete/nosuch'), 404, 'Model directory not found: nosuch');
  refused(await send(api, 'DELETE', '/api/models/vllm/incomplete/qwen3.8-27b'), 409, 'qwen3.8-27b is not an incomplete download');
  refused(await send(api, 'POST', '/api/models/local/register', { name: 'x', path: '/data/models/nosuch' }),
    404, 'Not found: /data/models/nosuch');
  refused(await send(api, 'GET', '/api/storage/detail?type=minio&name=nosuch'), 404, 'Bucket not found: nosuch');
  refused(await send(api, 'GET', '/api/storage/detail?type=qdrant&name=nosuch'), 404, 'Collection not found: nosuch');
  refused(await send(api, 'GET', '/api/storage/detail?type=nosuch&name=x'), 400, 'Unknown type: nosuch');
  assert.equal((await send(api, 'GET', '/api/storage/detail?type=minio&name=datasets')).status, 200);
  refused(await send(api, 'DELETE', '/api/vectors/collections/nosuch'), 404, 'Collection nosuch not found');
  refused(await send(api, 'DELETE', '/api/vectors/collections/a%20b'), 400, 'invalid collection name');
  assert.deepEqual((await send(api, 'DELETE', '/api/vectors/collections/docs')).body, { status: 'deleted', collection: 'docs' });
});

test('a user without the admin role gets the 403 on admin routes, and the rest as before', async () => {
  const api = createMockApi({ role: 'user' });
  for (const [method, url] of [
    ['GET', '/api/admin/users'], ['GET', '/api/keys'], ['POST', '/api/services/searxng/start'],
    ['POST', '/activate/inference-4gpu'], ['DELETE', '/api/vectors/collections/docs'],
    ['POST', '/api/operations/restart-service'],
  ]) {
    refused(await send(api, method, url), 403, ADMIN_ONLY);
  }
  assert.equal((await send(api, 'GET', '/api/services')).status, 200);
  assert.equal((await send(api, 'GET', '/status')).status, 200);
  // the default is an admin
  assert.equal((await send(createMockApi(), 'GET', '/api/admin/users')).status, 200);
});

test('restart: refused during a switch, and for a service with no container (#765 review)', async () => {
  const restart = (api, service) => send(api, 'POST', '/api/operations/restart-service', { service });
  refused(await restart(createMockApi({ switching: true }), 'searxng'), 409,
    'a profile switch is in progress; retry when it finishes', { code: 'busy' });
  // the GPU check comes first, as in api/operations.py
  assert.match((await restart(createMockApi({ switching: true }), 'vllm-pair-a')).body.detail.message, /is a GPU service/);
  assert.equal((await restart(createMockApi(), 'searxng')).status, 200);
});

test('the key bootstrap is open to a user; the setup wizard is not (api/access.py BOOTSTRAP_PATH)', async () => {
  const api = createMockApi({ role: 'user' });
  assert.notEqual((await send(api, 'POST', '/api/keys/bootstrap')).status, 403);
  refused(await send(api, 'POST', '/api/setup/bootstrap'), 403, ADMIN_ONLY);
  refused(await send(api, 'POST', '/api/keys/generate'), 403, ADMIN_ONLY);
});

test('custom loadouts: built-ins are read-only, an unknown one is 404, the active one is not changed', async () => {
  const api = createMockApi();
  const readOnly = (n) => `'${n}' is a built-in loadout (profiles.yaml) and is read-only; create a custom loadout under a new name`;
  refused(await send(api, 'PUT', '/loadouts/inference-4gpu', {}), 403, readOnly('inference-4gpu'));
  refused(await send(api, 'DELETE', '/loadouts/idle'), 403, readOnly('idle'));
  refused(await send(api, 'POST', '/loadouts', { name: 'image-studio' }), 403, readOnly('image-studio'));
  refused(await send(api, 'PUT', '/loadouts/nosuch', {}), 404, "No custom loadout 'nosuch'");
  refused(await send(api, 'DELETE', '/loadouts/nosuch'), 404, "No custom loadout 'nosuch'");
  refused(await send(api, 'POST', '/loadouts', { name: 'my-coder-pair' }), 409, "A loadout named 'my-coder-pair' already exists");
  assert.deepEqual((await send(api, 'DELETE', '/loadouts/my-coder-pair')).body, { name: 'my-coder-pair', deleted: true });
  assert.equal((await send(api, 'POST', '/loadouts', { name: 'brand-new' })).status, 201);
  const busy = "'my-coder-pair' is active or a switch is running; stop it before changing it";
  refused(await send(createMockApi({ switching: true }), 'PUT', '/loadouts/my-coder-pair', {}), 409, busy);
  refused(await send(createMockApi({ activeProfile: 'my-coder-pair' }), 'DELETE', '/loadouts/my-coder-pair'), 409, busy);
});

test('names the API has but data.js does not list are accepted', async () => {
  const api = createMockApi();
  assert.equal((await send(api, 'POST', '/api/services/mcp-fetch/start')).status, 200);
  assert.equal((await send(api, 'GET', '/api/services/n8n/logs')).status, 200);
  assert.equal((await send(api, 'POST', '/activate/inference-huihui-fp8-dual')).status, 200);
  assert.equal((await send(api, 'POST', '/api/operations/restart-service', { service: 'n8n' })).status, 200);
  // a GPU one is still gated
  assert.equal((await send(api, 'POST', '/api/services/vllm-huihui/start')).status, 409);
  // and they are not added to the list
  assert.equal((await send(api, 'GET', '/api/services')).body.n8n, undefined);
});

test('loading a model without a slot or model is FastAPI\'s 422', async () => {
  refused(await send(createMockApi(), 'POST', '/api/models/vllm/activate', { model: 'qwen3.8-27b' }), 422, 'slot: Field required',
    { errors: [{ loc: ['body', 'slot'], msg: 'Field required', type: 'missing' }] });
});

test('GPU rows as main.py _annotate_gpus: services joined, the type when they share one, nothing during a switch', async () => {
  const rows = async (options) => (await send(createMockApi(options), 'GET', '/status')).body.gpus
    .map((g) => [g.claimed_by_profile, g.active_service, g.service_type]);
  assert.deepEqual(await rows({ activeProfile: 'inference-4gpu' }), [
    ['inference-4gpu', 'vllm-4gpu', 'inference'], ['inference-4gpu', 'vllm-4gpu + vllm-embed', 'inference'],
    ['inference-4gpu', 'vllm-4gpu + whisper', null], ['inference-4gpu', 'vllm-4gpu', 'inference']]);
  assert.deepEqual(await rows({ activeProfile: 'inference-4gpu', switching: true }), Array(4).fill([null, null, null]));
  const services = (await send(createMockApi({ switching: true }), 'GET', '/api/services')).body;
  assert.equal(services['vllm-4gpu'].managed_by_loadout, null);
});

test('a restart finds a compose name that is not its container (redis); no name is an Object key', async () => {
  const api = createMockApi();
  assert.equal((await send(api, 'POST', '/api/operations/restart-service', { service: 'redis' })).status, 200);
  refused(await send(api, 'POST', '/api/services/constructor/start'), 404, 'Service constructor not found');
  refused(await send(api, 'POST', '/activate/toString'), 404, "Profile 'toString' not found");
});
