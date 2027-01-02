// The errors of the mock API, and the refusals it copies from the real one.
//
// Every error body has the API's one shape (loadout-manager/api/errors.py):
// {"detail": {"message", "errors"?, ...extra}}. Build it with error(); a 409
// for "something is already running" is busy() (it carries code: "busy").
//
// The checks below answer an unknown name with the API's 404 and give the 4xx
// the real handlers give, with their status and message, so a UI test or a
// local run sees the refusals and not only the happy path. Each one cites the
// handler it copies; when that handler changes, change it here
// (loadout-manager/tests/test_mock_api_refusals.py compares a few of them).
// A check returns an error reply, or null when the request may go on.

import * as d from './data.js';

export const reply = (status, body) => ({ __reply: true, status, body });
// An error answer in the API's shape: {"detail": {"message": ..., ...extra}}.
export const error = (status, message, extra = {}) => reply(status, { detail: { message, ...extra } });
// Caddy's forward_auth once the Authentik sign-in has expired: Authentik's 302 to
// its authorize endpoint on another origin (configs/caddy/Caddyfile.security). The
// mock's fetch gives a request sent with redirect: 'manual' an opaque redirect, and
// rejects any other like a browser does (that origin sends no CORS headers).
export const signInRedirect = () => ({
  __reply: true, status: 302, location: 'https://auth.ai.local/application/o/authorize/?client_id=mock',
});
// api/errors.py busy(): 409 for an action refused because one is already running.
export const busy = (message) => error(409, message, { code: 'busy' });

// ── request validation (api/errors.py _validation_error) ────────────────────

// FastAPI's 422 for a query parameter declared as Query(ge=..., le=...) (#720):
// the value, or an error reply. Pydantic's texts and types.
export function queryInt(query, name, { ge, le, fallback }) {
  const raw = query.get(name);
  if (raw === null) return { value: fallback };
  const fail = (msg, type) => ({
    refusal: reply(422, {
      detail: { message: `${name}: ${msg}`, errors: [{ loc: ['query', name], msg, type }] },
    }),
  });
  if (!/^\s*[+-]?\d+\s*$/.test(raw)) {
    return fail('Input should be a valid integer, unable to parse string as an integer', 'int_parsing');
  }
  const value = Number(raw);
  if (ge !== undefined && value < ge) return fail(`Input should be greater than or equal to ${ge}`, 'greater_than_equal');
  if (le !== undefined && value > le) return fail(`Input should be less than or equal to ${le}`, 'less_than_equal');
  return { value };
}

// [path, parameter, ge, le, default]: the bounded counts of the list routes.
const LIMITS = [
  ['/api/admin/auth-logs', 'limit', 1, 200, 50],          // api/admin.py MAX_AUTH_LOGS
  ['/api/operations/logs', 'limit', 1, 500, 50],          // api/operations.py MAX_LOG_LINES
  ['/api/models/hf/search', 'limit', 1, 50, 20],          // api/models.py MAX_HF_SEARCH_RESULTS
  ['/api/traces', 'limit', 1, 500, 50],                   // api/traces.py
  ['/api/traces', 'page', 1, undefined, 1],
  ['/api/backup/history', 'n', 1, 1000, 10],              // api/backup.py MAX_HISTORY_RUNS
  ['/api/backup/job', 'n', 0, 5000, 200],                 // api/jobs.py MAX_DESCRIBE_LINES
];

export function checkLimits(req) {
  if (req.method !== 'GET') return null;
  for (const [path, name, ge, le, fallback] of LIMITS) {
    if (path !== req.path) continue;
    const { refusal } = queryInt(req.query, name, { ge, le, fallback });
    if (refusal) return refusal;
  }
  return null;
}

// api/traces.py _NO_SUCH_FILTER: an empty value asks for no filter.
export function checkTraceFilters(req) {
  if (req.method !== 'GET' || req.path !== '/api/traces') return null;
  if (!req.query.get('model') && !req.query.get('status')) return null;
  return error(400, "The model and status filters are not supported: Langfuse's traces have neither. "
    + 'Filter with name=<the exact trace name> instead.');
}

// ── roles (api/access.py check_admin) ───────────────────────────────────────

export const ADMIN_GROUP = 'authentik Admins';
export const ADMIN_ONLY = `Admin only: sign in as a member of the '${ADMIN_GROUP}' group `
  + "or use an API key with scope 'admin'.";

const ADMIN_PREFIXES = ['/api/admin', '/api/secrets', '/api/keys', '/api/config'];
const ADMIN_WRITE_PREFIXES = ['/api/setup', '/api/stack/update', '/api/stack/rollback',
  '/api/backup/restore', '/loadouts', '/api/assistant', '/activate', '/stop', '/api/backup/run',
  '/api/training/start', '/api/training/stop', '/api/training/export',
  '/api/models/vllm/activate', '/api/models/vllm/download', '/schedule',
  '/api/operations/backup', '/api/operations/restart-service',
  '/api/operations/alert-routing', '/api/alerts/channels/test',
  '/api/backup/config', '/api/network', '/api/models/load-lora',
  '/api/operations/system-update', '/api/models/local/register',
  '/api/mcp', '/api/models/vllm/incomplete'];
const ADMIN_DELETE_PREFIXES = ['/api/backup', '/api/vectors/collections'];
const SERVICE_POWER = /^\/api\/services\/[^/]+\/(start|stop)$/;
const WRITES = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);
const under = (path, prefix) => path === prefix || path.startsWith(`${prefix}/`);

// api/access.py requires_admin (BOOTSTRAP_PATH, which guards itself, aside).
export function requiresAdmin(method, rawPath) {
  const path = rawPath.replace(/\/+$/, '') || '/';
  if (method === 'DELETE' && path === '/api/storage/file') return true;
  if (method === 'POST' && path === '/api/keys/bootstrap') return false;
  if (WRITES.has(method) && ADMIN_WRITE_PREFIXES.some((p) => under(path, p))) return true;
  if (WRITES.has(method) && SERVICE_POWER.test(path)) return true;
  if (method === 'DELETE' && ADMIN_DELETE_PREFIXES.some((p) => under(path, p))) return true;
  return ADMIN_PREFIXES.some((p) => under(path, p));
}

// role 'admin' (the default) may do anything; 'user' is refused the admin routes.
export function checkRole(req, role) {
  return role !== 'admin' && requiresAdmin(req.method, req.path) ? error(403, ADMIN_ONLY) : null;
}

// ── names the API has that data.js does not list ────────────────────────────
// data.js lists what the pages show; the API knows more. These are accepted
// (start, stop, logs, restart; activate) but not listed, so a test that names
// one in an override of the list is answered as by the API.
// test_mock_api_refusals.py checks that data.js and these together are exactly
// config.SERVICE_MAP (container, GPU or not) and profiles.yaml's built-ins.

// UI name -> [container, uses a GPU]
export const OTHER_SERVICES = {
  'vllm-huihui': ['vllm-huihui', true],
  'vllm-huihui-coder': ['vllm-huihui-coder', true],
  'vllm-huihui-fp8': ['vllm-huihui-fp8', true],
  'vllm-huihui-coder-fp8': ['vllm-huihui-coder-fp8', true],
  kohya: ['kohya', true],
  invokeai: ['invokeai', true],
  rembg: ['rembg', false],
  n8n: ['n8n', false],
  'openhands-overseer': ['openhands-overseer', false],
  'mcp-browser': ['mcp-browser', false],
  'mcp-code-exec': ['mcp-code-exec', false],
  'mcp-fetch': ['mcp-fetch', false],
  redis: ['authentik-redis', false],
  langfuse: ['langfuse', false],
  caddy: ['caddy', false],
};

// built-in loadout -> its services (profiles.yaml)
export const OTHER_LOADOUTS = {
  'inference-pair-b': ['vllm-pair-b'],
  'inference-huihui-4gpu': ['vllm-huihui', 'vllm-embed', 'whisper'],
  'inference-huihui-coder-4gpu': ['vllm-huihui-coder', 'vllm-embed', 'whisper'],
  'inference-huihui-fp8-dual': ['vllm-huihui-coder-fp8', 'vllm-huihui-fp8', 'vllm-embed', 'whisper'],
  'training-lora-image': ['kohya', 'label-studio'],
  'training-lora-text': ['axolotl'],
  'training-unsloth': ['unsloth'],
  'inference-4gpu-large': ['vllm-4gpu', 'whisper'],
  idle: [],
};

// name -> services of every loadout the mock knows (data.js's first)
const loadoutServices = () => ({
  ...Object.fromEntries(Object.entries(d.PROFILES).map(([n, p]) => [n, p.services])),
  ...OTHER_LOADOUTS,
});

// name -> {container, gpu, status, log_only_reason, compose_file} of every service the mock knows
export function knownServices() {
  const out = {};
  for (const [name, [container, gpu]] of Object.entries(OTHER_SERVICES)) {
    out[name] = { container, gpu, status: 'running', log_only_reason: null, compose_file: null };
  }
  return { ...out, ...d.services() };
}

// ── loadouts (main.py _claim_activation, _claim_stop, _write_loadout) ───────

export const SWITCH_BUSY = 'Profile switch already in progress';

// POST /activate/{name}: 404 for an unknown loadout, 409 busy during a switch.
export function refuseActivation(name, { switching }) {
  if (!Object.hasOwn(loadoutServices(), name)) return error(404, `Profile '${name}' not found`);
  if (switching) return busy(SWITCH_BUSY);
  return null;
}

// POST /stop during a switch (main.py _claim_stop drops the "already").
export const refuseStopAll = ({ switching }) => (switching ? busy(SWITCH_BUSY.replace('already ', '')) : null);

// POST /loadouts, PUT and DELETE /loadouts/{name}: built-ins are read-only (403),
// the active one or any during a switch is not changed (409), an unknown one is 404,
// an update with the `version` of an older entry is refused (409, code "changed").
export function refuseLoadoutWrite(op, name, { switching, active }, version) {
  const custom = Object.hasOwn(d.PROFILES, name) && d.PROFILES[name].custom;
  if (Object.hasOwn(loadoutServices(), name) && !custom) {
    return error(403, `'${name}' is a built-in loadout (profiles.yaml) and is read-only; `
      + 'create a custom loadout under a new name');
  }
  if (op !== 'create' && (switching || name === active)) {
    return error(409, `'${name}' is active or a switch is running; stop it before changing it`);
  }
  if (op === 'create' && custom) return error(409, `A loadout named '${name}' already exists`);
  if (op !== 'create' && !custom) return error(404, `No custom loadout '${name}'`);
  if (op === 'update' && version != null && version !== d.PROFILES[name].version) {
    return error(409, `'${name}' has been changed since it was opened, so nothing was saved`, { code: 'changed' });
  }
  return null;
}

// ── services (api/services.py, api/operations.py) ───────────────────────────

// config.SYSTEM_SERVICES: never stopped from the API.
const SYSTEM_SERVICES = new Set(['authentik', 'postgres', 'redis', 'caddy', 'open-webui', 'prometheus', 'grafana']);

// optional_services.opt_out_reason (DISABLED_SERVICES lists compose service names).
export const optOutReason = (service, disabled) => (disabled.includes(service)
  ? `${service} is listed in DISABLED_SERVICES in docker/.env, so this host does not start it`
  : null);

const serviceRow = (name) => {
  const known = knownServices();
  return Object.hasOwn(known, name) ? known[name] : null;
};

// services._gpu_gate: a GPU service outside the active loadout is refused, one
// in it is refused while a switch runs. Compose names (row.container) are what
// the profiles list, as in the API (_compose_service).
function gpuGate(name, row, { switching, active }) {
  if (!row.gpu) return null;
  const svc = row.container;
  const all = loadoutServices();
  const members = new Set(active ? all[active] ?? [] : []);
  if (!members.has(svc)) {
    const owners = Object.keys(all).filter((p) => all[p].includes(svc)).sort();
    const hint = owners.length
      ? `Activate a loadout that includes it with POST /activate/<profile> (${owners.join(', ')})`
      : 'Use POST /activate/<profile>';
    return error(409, `${name} uses GPUs and is only managed through loadouts`
      + (active ? ` (active profile: ${active})` : ' (no active profile)') + `. ${hint}.`);
  }
  return switching ? busy('A loadout switch or stop is in progress; retry when it finishes') : null;
}

const refuseLogOnly = (name, row) => (row.log_only_reason
  ? error(409, `${name} cannot be started or stopped here: ${row.log_only_reason}.`)
  : null);

export const unknownService = (name) => error(404, `Service ${name} not found`);

// POST /api/services/{name}/start (_gated_start)
export function refuseStart(name, state) {
  const row = serviceRow(name);
  if (!row) return unknownService(name);
  const optedOut = optOutReason(row.container, state.disabled);
  return refuseLogOnly(name, row)
    ?? (optedOut ? error(409, `${optedOut}.`) : null)
    ?? gpuGate(name, row, state);
}

// POST /api/services/{name}/stop (stop_service)
export function refuseStop(name, state) {
  const row = serviceRow(name);
  if (!row) return unknownService(name);
  const system = SYSTEM_SERVICES.has(name)
    ? error(409, `${name} is a system service the platform depends on, so it is not stopped from here. `
      + 'Restart it on the Operations page, or stop it on the host with docker compose.')
    : null;
  return refuseLogOnly(name, row) ?? system ?? gpuGate(name, row, state);
}

// GET /api/services/{name}/logs (n: 400, not 422) and .../logs/stream (tail).
const MAX_LOG_LINES = 20000;
export function refuseLogs(name, query, param) {
  const raw = query.get(param);
  const lo = param === 'n' ? 1 : 0;
  if (raw !== null) {
    const n = Number(raw);
    if (!Number.isInteger(n) || n < lo || n > MAX_LOG_LINES) {
      // FastAPI's own 422 for text that is no integer; the range is the handler's 400
      if (!/^\s*[+-]?\d+\s*$/.test(raw)) return queryInt(query, param, {}).refusal;
      return error(400, `${param} must be between ${lo} and ${MAX_LOG_LINES}`);
    }
  }
  return serviceRow(name) ? null : unknownService(name);
}

// POST /api/operations/restart-service: runtime.find_service knows compose
// service and container names, not the UI's names.
const SELF_SERVICE = 'loadout-manager';
function composeEntry(name) {
  const ops = d.opsServices().services.find((s) => s.name === name || s.container === name);
  if (ops) {
    return { name: ops.name, container: ops.container, compose_file: ops.compose_file, gpu: ops.gpu, status: ops.status };
  }
  // by container or compose name; the compose name is the container's, but for
  // OTHER_SERVICES, which are listed by it (redis, container authentik-redis)
  const entries = Object.entries(knownServices()).map(([key, row]) => [Object.hasOwn(OTHER_SERVICES, key) ? key : row.container, row]);
  const [compose, row] = entries.find(([c, r]) => c === name || r.container === name) ?? [];
  return row ? {
    name: compose, container: row.container, compose_file: row.compose_file, gpu: row.gpu,
    status: row.status, log_only_reason: row.log_only_reason,
  } : null;
}

export function refuseRestart(service, { disabled, active, switching }) {
  const name = (service || '').trim();
  if (!name) return error(400, 'service is required');
  const entry = composeEntry(name);
  // Python's repr of the name
  if (!entry) return error(404, `'${name}' is not a service in the compose files`);
  const label = entry.name;
  if (label === SELF_SERVICE || entry.container === SELF_SERVICE) {
    return error(409, `${SELF_SERVICE} cannot recreate itself from the API (the container would be `
      + `removed with the request). On the host: docker compose -f docker/${entry.compose_file} `
      + `up -d --force-recreate ${label}`);
  }
  const optedOut = optOutReason(label, disabled);
  if (optedOut) return error(409, `${optedOut}.`);
  if (entry.gpu) {
    const names = new Set([entry.name, entry.container]);
    const all = loadoutServices();
    const loadouts = Object.keys(all).filter((p) => all[p].some((s) => names.has(s)));
    let hint = 'Activate a loadout that includes it.';
    if (loadouts.includes(active)) hint = `The loadout ${active} is active: stop it and activate it again.`;
    else if (loadouts.length) hint = `Activate one of: ${loadouts.join(', ')}.`;
    return error(409, `${label} is a GPU service, owned by the active loadout; restarting it on its own `
      + `can contend for VRAM. ${hint}`);
  }
  // _restart: what Docker says of it, then the switch (secrets.outside_switch)
  if (entry.status === 'not_deployed') {
    return error(409, `${label} has no container on this host (not deployed); there is nothing to restart`);
  }
  if (entry.log_only_reason && !['running', 'restarting'].includes(entry.status)) {
    return error(409, `${label} is ${entry.status} and is not started from here: ${entry.log_only_reason}.`);
  }
  return switching ? busy(RESTART_BUSY) : null;
}
export const RESTART_BUSY = 'a profile switch is in progress; retry when it finishes';

// ── stack rollback (api/stack.py _rollback) ─────────────────────────────────

// A service GET /api/stack/images lists with a previous image can be rolled back.
// Not copied: the API's answers for a lock-step companion and for a service the
// stack update does not apply; here they are "No previous image".
export function refuseRollback(service) {
  const row = serviceRow(service);
  if (!row) return error(404, `Service ${service} not found`);
  if (row.database) return error(409, `${row.container} holds a database, so it is not rolled back here.`);
  if (row.gpu) {
    return error(409, `${row.container} is a GPU/loadout service; the active loadout owns it. Roll back its `
      + 'image on the host, then stop the loadout and activate it again');
  }
  if (d.stackImages().images.some((i) => i.service === service && i.previous_digest)) return null;
  // the mock does not know the compose file of every service
  const key = row.compose_file ? ` (${row.compose_file}:${row.container})` : '';
  return error(404, `No previous image is recorded for ${row.container}${key}: `
    + 'POST /api/stack/update has not replaced its image since recording was added');
}

// ── voice (api/voice.py) ────────────────────────────────────────────────────

// POST /api/voice/transcribe: 409 when the active loadout has no whisper.
export function refuseTranscribe({ active, switching }) {
  if (switching) return null;
  const all = loadoutServices();
  if (active && all[active]?.includes('whisper')) return null;
  const owners = Object.keys(all).filter((p) => all[p].includes('whisper')).sort();
  const where = active ? `not in the active loadout ('${active}')` : 'no loadout is active';
  return error(409, `Whisper unavailable: ${where}; switch to one that includes it: ${owners.join(', ')}`);
}

// POST /api/voice/synthesize. The limit is api/limits.py MAX_SPEECH_CHARS, what
// the piper-openai adapter takes; it counts characters as Python does.
const MAX_SPEECH_CHARS = 4096;
export function refuseSynthesize(body) {
  const text = String(body?.text ?? '');
  if (!text.trim()) return error(400, 'text must not be empty');
  const length = [...text].length;
  if (length > MAX_SPEECH_CHARS) {
    return error(422, `text is too long to speak: ${length} characters, the limit is ${MAX_SPEECH_CHARS}`);
  }
  return null;
}

// ── models, storage, vectors (api/models.py, api/storage.py, api/vectors.py) ─

const VLLM_SLOTS = ['pair-a', 'pair-b', '4gpu'];
// api/vectors.py _COLLECTION_RE (api/storage.py checks Qdrant names by it too)
const QDRANT_NAME = /^(?!\.+$)[A-Za-z0-9_.-]{1,64}$/;

// POST /api/models/vllm/activate: a model the vLLM model directory has.
export function refuseModelActivate(body) {
  for (const field of ['slot', 'model']) {
    if (typeof body?.[field] !== 'string') {
      const [msg, type] = body?.[field] === undefined ? ['Field required', 'missing'] : ['Input should be a valid string', 'string_type'];
      return reply(422, { detail: { message: `${field}: ${msg}`, errors: [{ loc: ['body', field], msg, type }] } });
    }
  }
  if (!VLLM_SLOTS.includes(body?.slot)) return error(400, `Unknown slot: ${body?.slot ?? 'None'}`);
  const model = d.vllmLocal().models.find((m) => m.name === body?.model);
  if (!model) return error(404, `Model directory not found: ${body?.model}`);
  return model.warning ? error(409, model.warning) : null;
}

// DELETE /api/models/vllm/incomplete/{name}: only a partial download.
export function refuseDeleteIncomplete(name) {
  const local = d.vllmLocal();
  const partial = [...local.incomplete, ...local.incomplete_downloads].map((m) => (typeof m === 'string' ? m : m.name));
  if (partial.includes(name)) return null;
  if (local.models.some((m) => m.name === name)) return error(409, `${name} is not an incomplete download`);
  return error(404, `Model directory not found: ${name}`);
}

// POST /api/models/local/register: a path that exists (here: one GET /api/models/local lists).
export function refuseRegister(body) {
  const paths = d.localModels().models.map((m) => m.path);
  return paths.includes(body?.path) ? null : error(404, `Not found: ${body?.path}`);
}

// GET /api/storage/detail?type=&name=
export function refuseStorageDetail(type, name) {
  const known = (kind) => d.storageSummary().collections[kind].some((c) => c.name === name || c.path === name);
  if (type === 'qdrant') {
    if (!QDRANT_NAME.test(name ?? '')) return error(400, `Invalid collection name: '${name}'`);
    return known('qdrant') ? null : error(404, `Collection not found: ${name}`);
  }
  if (type === 'minio') return known('minio') ? null : error(404, `Bucket not found: ${name}`);
  // A database that does not exist cannot be connected to: the API says so as it does for a down Postgres.
  if (type === 'postgres') return known('postgres') ? null : error(503, 'Postgres unavailable');
  if (type === 'filesystem') return known('filesystem') ? null : error(404, `Directory not found: ${name}`);
  return error(400, `Unknown type: ${type}`);
}

// DELETE /api/vectors/collections/{name}
export function refuseDeleteCollection(name) {
  if (!QDRANT_NAME.test(name)) return error(400, 'invalid collection name');
  return d.vectorCollections().collections.some((c) => c.name === name)
    ? null : error(404, `Collection ${name} not found`);
}
