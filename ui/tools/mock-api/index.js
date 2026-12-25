// A fake loadout-manager for the UI tests and the screenshot script.
//
//   const api = createMockApi({ mode: 'normal' });
//   globalThis.fetch = api.fetch;                       // Vitest
//   page.route(isApi, (route) => api.playwright(route)); // tools/screenshots
//
// Modes (what the backend is doing):
//   normal       every endpoint answers with realistic data
//   unavailable  the {"available": false, "reason": ...} answers and empty lists
//                that the real API gives when Prometheus, Docker, Authentik,
//                NVML ... cannot be reached
//   network      every request fails to connect (fetch rejects with a TypeError)
//   401          every request is refused: {"detail": "Authentication required"}
//   500          every request fails: {"detail": "Internal Server Error"}
//
// `overrides` replaces single endpoints: { 'GET /api/alerts': (req) => reply } where
// `reply` is a body (200) or the result of reply(status, body) / sse([...]).
// Requests to a path with no route get the backend's own 404 and are listed in
// `api.unmocked`, so a page that calls an endpoint the backend does not have is visible.

import * as d from './data.js';
import * as assistant from './assistant.js';

export const MODES = ['normal', 'unavailable', 'network', '401', '500'];

export const reply = (status, body) => ({ __reply: true, status, body });
export const sse = (lines) => ({
  __reply: true, status: 200, contentType: 'text/event-stream',
  text: lines.map((l) => `data: ${l}\n\n`).join(''),
});

const FAILURES = {
  401: () => reply(401, { detail: 'Authentication required' }),
  500: () => reply(500, { detail: 'Internal Server Error' }),
};

// path template -> RegExp; ":name" matches one segment.
function compile(path) {
  const names = [];
  const src = path.replace(/[.*+?^${}()|[\]\\]/g, '\\$&').replace(/:(\w+)/g, (_, n) => {
    names.push(n);
    return '([^/]+)';
  });
  return { re: new RegExp(`^${src}$`), names };
}

// POST /api/models/vllm/download (api/models.py): a complete model under
// local_name is replaced only with overwrite: true; otherwise 409 naming the
// slots that serve it (#398). A partial download is resumed without it.
function vllmDownload(r) {
  const name = r.body?.local_name;
  const local = d.vllmLocal();
  if (!r.body?.overwrite && local.models.some((m) => m.name === name)) {
    const slots = Object.entries(local.slots).filter(([, m]) => m === name).map(([s]) => s);
    const served = slots.length ? ` and is served by ${slots.join(', ')}` : '';
    return reply(409, { detail: {
      message: `${name} already exists in the vLLM model directory${served}; send overwrite: true to replace it, or pick another name`,
      code: 'model_exists', local_name: name, slots,
    } });
  }
  return { status: 'started', repo_id: r.body?.repo_id, local_name: name };
}

// DELETE /api/models/vllm/download/incomplete/{name}: partial downloads only.
function deleteIncomplete(name) {
  if (!d.vllmLocal().incomplete.includes(name)) {
    return reply(409, { detail: `${name} is not an incomplete download` });
  }
  return { status: 'deleted', name };
}

// [method, path, normal, unavailable?]. `unavailable` defaults to `normal`.
const ROUTES = [
  // core
  ['GET', '/status', (r) => d.status({ now: r.now }), () => d.statusNoTelemetry()],
  ['GET', '/loadouts', () => d.loadouts(), () => ({})],
  ['GET', '/loadouts/catalog', () => d.catalog()],
  ['POST', '/loadouts', () => reply(201, { name: 'new-loadout', created: true })],
  ['PUT', '/loadouts/:name', (r) => ({ name: r.params.name, updated: true })],
  ['DELETE', '/loadouts/:name', (r) => ({ name: r.params.name, deleted: true })],
  ['POST', '/activate/:name', (r) => ({ message: `Switching to '${r.params.name}'`, status: 'switching' })],
  ['POST', '/stop', () => ({ message: 'All services stopped', status: 'stopped' })],
  ['GET', '/health', () => ({ status: 'ok' })],
  ['GET', '/api/version', () => d.version()],
  ['GET', '/api/activity', (r) => d.activity({ now: r.now }), () => ({ events: [] })],

  // loadout assistant
  // The saved configs are stateful per mock instance (tools/mock-api/assistant.js).
  ['GET', '/api/assistant/config', (r) => assistant.state(r.store)],
  ['PUT', '/api/assistant/config', (r) => assistant.update(r.store, assistant.state(r.store).name, r.body)],
  ['GET', '/api/assistant/configs', (r) => {
    const st = assistant.state(r.store);
    return { active: st.name, configs: st.configs, providers: st.providers };
  }],
  ['POST', '/api/assistant/configs', (r) => assistant.create(r.store, r.body)],
  ['PUT', '/api/assistant/configs/:name', (r) => assistant.update(r.store, r.params.name, r.body)],
  ['DELETE', '/api/assistant/configs/:name', (r) => assistant.remove(r.store, r.params.name)],
  ['POST', '/api/assistant/configs/:name/activate', (r) => assistant.activate(r.store, r.params.name)],
  ['POST', '/api/assistant/configs/:name/test', (r) => assistant.test(r.store, r.params.name, r.body)],
  ['GET', '/api/assistant/discover', () => d.assistantDiscover(), () => ({ servers: [] })],
  ['POST', '/api/assistant/test', (r) => assistant.test(r.store, null, r.body)],
  ['POST', '/api/assistant/chat', () => d.assistantChat()],
  ['POST', '/api/assistant/confirm', () => ({ message: "Switching to 'inference-pair-a'", status: 'switching' })],
  ['POST', '/api/assistant/dismiss', () => ({ dismissed: true })],

  // services
  ['GET', '/api/services', () => d.services(), () => ({})],
  ['POST', '/api/services/:name/start', (r) => ({ name: r.params.name, status: 'starting' })],
  ['POST', '/api/services/:name/stop', (r) => ({ name: r.params.name, status: 'stopping' })],
  ['GET', '/api/services/:name/logs', () => d.logLines(), () => ({ logs: [] })],
  ['GET', '/api/services/:name/logs/stream', () => sse(['2026-11-29T11:00:00.000000000Z INFO stream line one'])],

  // monitor
  ['GET', '/api/metrics/gpu', () => d.metricsGpu(), () => d.metricsGpuNvmlDown()],
  ['GET', '/api/metrics/system', () => d.metricsSystem()],
  ['GET', '/api/metrics/containers', () => d.metricsContainers(),
    () => ({ available: false, reason: 'Prometheus could not be queried for container metrics (ConnectError)' })],
  ['GET', '/api/metrics/gpu/history', (r) => d.gpuHistory(r.query.get('range') || '1h', r.now),
    () => ({ available: false, reason: 'Prometheus is unreachable (ConnectError)' })],
  ['GET', '/api/metrics/system/history', (r) => d.systemHistory(r.query.get('range') || '1h', r.now),
    () => ({ available: false, reason: 'Prometheus is unreachable (ConnectError)' })],
  ['GET', '/api/alerts', () => d.alerts(), () => []],
  ['GET', '/api/alerts/history', () => d.alertHistory(), () => ({ alerts: [] })],
  ['GET', '/api/alerts/channels', () => d.alertChannels(), () => d.alertChannelsNone()],
  ['POST', '/api/alerts/channels/test', () => d.alertChannelsTest(),
    () => reply(409, { detail: 'No notification channel is configured (see docs/runbooks/alert-notifications.md)' })],
  ['GET', '/api/traces', () => d.traces(),
    () => ({ available: false, reason: 'Langfuse API keys are not configured', traces: [], count: 0, total: null })],

  // expose
  ['GET', '/api/keys', () => d.keys(), () => ({ keys: [], count: 0 })],
  ['POST', '/api/keys/generate', (r) => d.generatedKey(r.query.get('name'), r.query.get('scope'))],
  ['DELETE', '/api/keys/:name', (r) => ({ status: 'deleted', name: r.params.name })],
  ['GET', '/api/mcp/servers', () => d.mcpServers()],
  ['POST', '/api/mcp/test', (r) => d.mcpTest(r.query.get('name'))],
  ['GET', '/api/network', () => d.network(), () => d.networkNoCaddy()],

  // resources
  ['GET', '/api/models/vllm/local', () => d.vllmLocal(), () => ({ models: [], slots: { 'pair-a': null, 'pair-b': null, '4gpu': null }, incomplete: [], incomplete_downloads: [] })],
  ['GET', '/api/models/local', () => d.localModels(), () => ({ roots: ['/data/models'], models: [] })],
  ['GET', '/api/models/hf/search', (r) => d.hfSearch(r.query.get('q'))],
  ['POST', '/api/models/vllm/activate', (r) => ({ slot: r.body?.slot, model: r.body?.model, status: 'active' })],
  ['POST', '/api/models/vllm/download', (r) => vllmDownload(r)],
  ['DELETE', '/api/models/vllm/download/incomplete/:name', (r) => deleteIncomplete(r.params.name)],
  ['GET', '/api/models/vllm/download/status', () => ({}), () => ({})],
  ['POST', '/api/models/vllm/download/cancel', () => reply(409, { detail: 'No download is in progress' })],
  ['POST', '/api/models/local/register', (r) => ({ name: r.body?.name, status: 'registered' })],
  ['POST', '/api/models/load-lora', () => reply(501, { detail: 'Loading a LoRA is not implemented' })],
  ['GET', '/api/storage/summary', () => d.storageSummary(),
    () => ({ partitions: [], collections: { minio: [], qdrant: [], postgres: [], filesystem: [] } })],
  ['GET', '/api/storage/detail', (r) => d.storageDetail(r.query.get('type'), r.query.get('name'))],
  ['GET', '/api/storage/buckets', () => ({ buckets: [{ name: 'datasets', size: 4294967296, created: '2026-09-01T00:00:00' }] }), () => ({ buckets: [] })],
  ['GET', '/api/storage/list', () => ({ files: [{ name: 'train.jsonl', size: 1288490188, is_dir: false, modified: 1763632800 }], path: '/data/datasets/text/formatted' }),
    () => ({ files: [], path: '/data/datasets/text/formatted' })],
  ['GET', '/api/storage/preview', (r) => ({ path: r.query.get('path'), lines: ['{"text": "hello"}'], total_lines: 1 })],
  ['GET', '/api/vectors/collections', () => d.vectorCollections(), () => ({ collections: [] })],
  ['DELETE', '/api/vectors/collections/:name', (r) => ({ status: 'deleted', collection: r.params.name })],

  // backups (api/backup.py) and the Operations alias
  ['GET', '/api/backup/config', () => d.backupConfig(), () => d.backupConfigNoTimer()],
  ['GET', '/api/backup/history', () => d.backupHistory(), () => ({ backups: [] })],
  ['PATCH', '/api/backup/config', () => reply(501, { detail: 'The backup schedule is the systemd timer on the host.' })],
  ['POST', '/api/backup/run', () => sse(['Running scripts/backup.sh in a helper container...', '✓ Backup complete'])],
  ['GET', '/api/backup/job', () => ({ job: null })],
  ['GET', '/api/backup/job/stream', () => reply(404, { detail: 'No backup has been started from the API' })],
  ['DELETE', '/api/backup/:id', (r) => ({ status: 'deleted', backup_id: r.params.id })],

  // settings
  ['GET', '/api/secrets', () => d.secrets(), () => ({ secrets: [] })],
  ['POST', '/api/secrets/:key/rotate', (r) => ({ status: 'rotated', key: r.params.key, affects: [], services: [] })],
  ['GET', '/api/config', () => d.config(), () => ({ config: [] })],
  ['PATCH', '/api/config/:key', (r) => ({ status: 'updated', key: r.params.key, affects: [], services: [] })],
  ['GET', '/api/stack/images', () => d.stackImages(), () => ({ images: [] })],
  ['POST', '/api/stack/update', () => sse([
    'Pulling images...',
    'Manual update needed: postgres holds a database, so it was not recreated.',
    'Update complete',
  ])],
  ['GET', '/api/auth/status', () => d.authStatus(), () => ({ running: false, port: 9100 })],
  ['GET', '/api/auth/users', () => d.authUsers(), () => d.authUsersNoToken()],

  // admin
  ['GET', '/api/admin/status', () => d.adminStatus(),
    () => reply(503, { detail: { authentik: 'token_not_configured', message: 'AUTHENTIK_TOKEN is not set', url: 'https://auth.ai.local' } })],
  ['GET', '/api/admin/users', () => d.adminUsers(), () => d.noToken({ users: [], count: 0 })],
  ['GET', '/api/admin/groups', () => d.adminGroups(), () => d.noToken({ groups: [] })],
  ['GET', '/api/admin/oauth2-apps', () => d.adminApps(), () => d.noToken({ applications: [], count: 0 })],
  ['GET', '/api/admin/security-policies', () => d.adminPolicies()],
  ['GET', '/api/admin/auth-logs', () => d.adminLogs(), () => d.noToken({ logs: [], total: 0 })],

  // operations
  ['GET', '/api/operations/health', () => d.opsHealth(), () => d.opsHealthDegraded()],
  ['GET', '/api/operations/services', () => d.opsServices(), () => d.opsServicesNoDocker()],
  ['GET', '/api/operations/diagnostics', () => d.opsDiagnostics()],
  ['GET', '/api/operations/runbook', () => d.opsRunbook()],
  ['GET', '/api/operations/logs', (r) => d.opsLogs(r.query.get('service') || undefined),
    (r) => d.opsLogsMissing(r.query.get('service') || undefined)],
  ['POST', '/api/operations/backup', () => sse(['Running scripts/backup.sh in a helper container...', '✓ Backup complete'])],
  ['POST', '/api/operations/restart-service', (r) => ({ service: r.body?.service, current_status: 'running' })],

  // voice
  ['GET', '/api/voice/status', () => d.voiceStatus(), () => reply(503, d.voiceNotReady())],
  ['GET', '/api/voice/voices', () => d.voiceVoices()],
  ['GET', '/api/voice/models', () => d.voiceModels()],

  // training
  ['GET', '/api/training/status', () => d.trainingStatus()],
  ['POST', '/api/training/start', () => reply(501, { detail: 'Cannot start a training job from the API.' })],
  ['POST', '/api/training/stop', () => reply(501, { detail: 'Cannot stop a training job from the API.' })],
  ['POST', '/api/training/export', () => reply(501, { detail: 'Cannot export a checkpoint from the API.' })],

  // first-boot wizard
  // A running system has finished the wizard; a test for the wizard overrides this.
  ['GET', '/api/setup/status', () => ({ complete: true, source: 'flag', flag_path: '/data/.setup-complete' })],
  ['POST', '/api/setup/probe', () => d.setupProbe()],
  ['POST', '/api/setup/recommend', () => d.setupRecommend()],
  ['POST', '/api/setup/generate-secrets', () => d.setupSecrets()],
  ['POST', '/api/setup/network', (r) => ({
    wireguard_pubkey: 'mock-wireguard-public-key=',
    caddy_enabled: r.body?.enable_caddy !== false,
  })],
  ['POST', '/api/setup/provision', () => sse(['Provisioning...', 'Provisioning complete'])],
  ['POST', '/api/setup/validate', () => sse(['Validating...', 'Validation complete'])],
  ['POST', '/api/setup/complete', () => ({ status: 'complete' })],
  ['DELETE', '/api/setup/completion-flag', () => ({ status: 'deleted' })],
].map(([method, path, normal, unavailable]) => ({ method, path, ...compile(path), normal, unavailable: unavailable || normal }));

// Not served by the backend (the UI asks for them anyway; see the tests that name them).
// /api/storage/buckets/:bucket, /api/vectors/re-embed, /api/storage/upload.

export function createMockApi({ mode = 'normal', overrides = {}, now = Date.now() } = {}) {
  if (!MODES.includes(mode)) throw new Error(`unknown mock API mode: ${mode}`);
  const state = { mode };
  const store = {};       // per-instance state for the stateful mocks (assistant configs)
  const calls = [];       // { method, path, query, body }
  const unmocked = [];    // "METHOD /path" with no route
  let inflight = 0;

  async function respond(method, rawUrl, bodyText) {
    const url = new URL(rawUrl, 'http://localhost:8800');
    const path = url.pathname;
    let body = bodyText;
    try { body = bodyText ? JSON.parse(bodyText) : undefined; } catch { /* leave as text (FormData etc.) */ }
    const req = { method, path, query: url.searchParams, body, now, params: {}, store };
    calls.push({ method, path, query: url.search, body });

    if (state.mode === 'network') throw new TypeError('Failed to fetch');

    const key = `${method} ${path}`;
    let result;
    const route = ROUTES.find((rt) => rt.method === method && rt.re.test(path));
    if (state.mode === '401' || state.mode === '500') {
      result = FAILURES[state.mode]();
      if (!route && !overrides[key]) unmocked.push(key);
    } else if (overrides[key]) {
      result = overrides[key](req);
    } else if (route) {
      const m = route.re.exec(path);
      route.names.forEach((n, i) => { req.params[n] = decodeURIComponent(m[i + 1]); });
      result = (state.mode === 'unavailable' ? route.unavailable : route.normal)(req);
    } else {
      unmocked.push(key);
      result = reply(404, { detail: 'Not Found' });
    }
    return result;
  }

  // -> { status, contentType, text }
  async function handle(method, rawUrl, bodyText) {
    inflight += 1;
    try {
      const result = await respond(method, rawUrl, bodyText);
      if (result && result.__reply) {
        return {
          status: result.status,
          contentType: result.contentType || 'application/json',
          text: result.text ?? JSON.stringify(result.body),
        };
      }
      return { status: 200, contentType: 'application/json', text: JSON.stringify(result) };
    } finally {
      inflight -= 1;
    }
  }

  // window.fetch stand-in.
  const fetchImpl = async (input, init = {}) => {
    const request = typeof Request !== 'undefined' && input instanceof Request ? input : null;
    const url = request ? request.url : input instanceof URL ? input.href : String(input);
    const method = String(init.method || request?.method || 'GET').toUpperCase();
    const bodyText = typeof init.body === 'string' ? init.body : undefined;
    const { status, contentType, text } = await handle(method, url, bodyText);
    return new Response(text, { status, headers: { 'Content-Type': contentType } });
  };

  return {
    get mode() { return state.mode; },
    setMode(next) { state.mode = next; },
    calls,
    unmocked,
    get inflight() { return inflight; },
    handle,
    fetch: fetchImpl,
    // Calls to `path` (optionally one method).
    callsTo(path, method) { return calls.filter((c) => c.path === path && (!method || c.method === method)); },
    // Playwright: fulfil or abort a routed request.
    async playwright(route) {
      const request = route.request();
      try {
        const { status, contentType, text } = await handle(request.method(), request.url(), request.postData() || undefined);
        await route.fulfill({ status, contentType, body: text });
      } catch {
        await route.abort('connectionrefused');
      }
    },
  };
}

// The URLs the UI sends to the backend (the same list vite.config.js proxies).
export const isApiPath = (pathname) =>
  pathname.startsWith('/api/') || /^\/(status|loadouts|activate|stop|health)(\/|$)/.test(pathname);
