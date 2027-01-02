// A fake loadout-manager for the UI tests and the screenshot script.
//
//   const api = createMockApi({ mode: 'normal' });
//   globalThis.fetch = api.fetch;                       // Vitest
//   page.route(isApi, (route) => api.playwright(route)); // tools/screenshots
//
// Modes (what the backend is doing):
//   normal       every endpoint answers with realistic data
//   unavailable  the answers the real API gives when Prometheus, Docker, Authentik,
//                NVML ... cannot be reached: 503 {"detail": {"message": ...}} where
//                the API answers 503 (#289), else empty lists or the null /
//                {"available": false} fields that are part of a larger answer
//   network      every request fails to connect (fetch rejects with a TypeError)
//   401          every request is refused: {"detail": {"message": "Authentication required"}}
//   500          every request fails: {"detail": {"message": "Internal server error; ..."}}
//
// Every error body has the API's one shape (api/errors.py): {"detail": {"message",
// "errors"?}}; build it with error(status, message, extra) from ./refusals.js.
//
// Like the API, the mock refuses (refusals.js): an unknown service, loadout,
// model, bucket or collection is a 404, and the 4xx of the real handlers are
// given with their status and message (a GPU service outside its loadout, an
// opted-out service, a second switch, an out-of-range limit ...). Options:
//   activeProfile    the active loadout (default: data.js's, inference-4gpu); the GPU
//                    gates of start, stop and restart go by it, GET /status names it
//   role             'admin' (default) or 'user': a user gets the API's 403 on admin routes
//   disabledServices compose names in DISABLED_SERVICES: their start is refused
//   switching        a loadout switch is running (GET /status says so; a switch is busy)
//   holdSwitch       an accepted activation leaves the switch running until
//                    api.setSwitching(false); without it a switch ends at once
//   unusableKeys     assistant configs whose stored API key cannot be sent
//   badSettings      {config name: [field, ...]}: assistant settings stored with a wrong type
//   missingSettings  {config name: [field, ...]}: assistant settings the stored config lacks
//
// `overrides` replaces single endpoints: { 'GET /api/alerts': (req) => reply } where
// `reply` is a body (200) or the result of reply(status, body) / sse([...]).
// Requests to a path with no route get the backend's own 404 and are listed in
// `api.unmocked`, so a page that calls an endpoint the backend does not have is visible.

import * as admin from './admin.js';
import * as d from './data.js';
import * as assistant from './assistant.js';
import * as no from './refusals.js';
import { error, reply } from './refusals.js';

export const MODES = ['normal', 'unavailable', 'network', '401', '500'];

export { busy, error, reply, signInRedirect } from './refusals.js';
export const sse = (lines) => ({
  __reply: true, status: 200, contentType: 'text/event-stream',
  text: lines.map((l) => `data: ${l}\n\n`).join(''),
});

const FAILURES = {
  401: () => error(401, 'Authentication required'),
  500: () => error(500, 'Internal server error; see the loadout-manager log'),
};

const logsReply = (r, body) => (r.query.get('download')
  ? { __reply: true, status: 200, contentType: 'text/plain; charset=utf-8', text: body.logs.map((l) => `${l}\n`).join('') }
  : body);

// main.py SERVICE_TYPES
const SERVICE_TYPES = {
  'vllm-pair-a': 'inference', 'vllm-pair-b': 'inference', 'vllm-4gpu': 'inference', 'vllm-embed': 'inference',
  'vllm-huihui': 'inference', 'vllm-huihui-coder': 'inference', 'vllm-huihui-fp8': 'inference',
  'vllm-huihui-coder-fp8': 'inference', axolotl: 'training', kohya: 'training', unsloth: 'training',
  comfyui: 'image', invokeai: 'image', rembg: 'image',
};

// GET /status's active_profile, running_services and GPU rows for the activeProfile
// and switching options, as main.py _annotate_gpus: a GPU is claimed by the
// loadout when it is one of its exclusive_gpus or one of its services runs on
// it (the GPUs of the service in data.js stand in for gpu_assignment);
// active_service joins those services with " + ", service_type is theirs when
// they share one. During a switch no GPU is claimed.
function activeOf(st) {
  if (!st.activeSet && !st.switching) return {};
  const active = st.activeSet ? st.active : d.status().active_profile;
  const profile = active && !st.switching ? d.PROFILES[active] : null;
  const gpusOf = Object.fromEntries(Object.values(d.services()).map((s) => [s.container, s.gpus]));
  const rows = d.status().gpus.map((g) => {
    const i = String(g.index);
    const svcs = (profile?.services ?? []).filter((svc) => gpusOf[svc]?.includes(i));
    const types = new Set(svcs.map((svc) => SERVICE_TYPES[svc] ?? null));
    const claimed = Boolean(profile) && (profile.exclusive_gpus.includes(i) || svcs.length > 0);
    return {
      ...g,
      claimed_by_profile: claimed ? active : null,
      active_service: claimed && svcs.length ? svcs.join(' + ') : null,
      service_type: claimed && svcs.length && types.size === 1 ? [...types][0] : null,
    };
  });
  if (!st.activeSet) return { gpus: rows };
  return {
    active_profile: active,
    running_services: d.PROFILES[active] ? [...d.PROFILES[active].services] : [],
    gpus: rows,
  };
}

// GET /loadouts with `active` on the activeProfile option's loadout.
function loadoutsOf(st) {
  const all = d.loadouts();
  if (st.activeSet) for (const [name, p] of Object.entries(all)) p.active = name === st.active;
  return all;
}

// GET /api/services with the activeProfile and disabledServices options applied:
// managed_by_loadout and disabled_reason as api/services.py sets them.
function servicesOf(st) {
  const list = d.services();
  if (!st.activeSet && !st.switching && st.disabled.length === 0) return list;
  const members = new Set(st.active && !st.switching ? d.PROFILES[st.active].services : []);
  for (const [name, row] of Object.entries(list)) {
    // null for all during a switch
    if (st.activeSet || st.switching) row.managed_by_loadout = members.has(name) || members.has(row.container) ? st.active : null;
    row.disabled_reason = no.optOutReason(row.container, st.disabled);
  }
  return list;
}

// path template -> RegExp; ":name" matches one segment.
function compile(path) {
  const names = [];
  const src = path.replace(/[.*+?^${}()|[\]\\]/g, '\\$&').replace(/:(\w+)/g, (_, n) => {
    names.push(n);
    return '([^/]+)';
  });
  return { re: new RegExp(`^${src}$`), names };
}

// POST /api/secrets/rotate-all (api/secrets.py), of the secrets GET /api/secrets lists.
function rotateAll() {
  const { secrets } = d.secrets();
  const rotatable = secrets.filter((s) => s.rotatable);
  // a database is never recreated (#233)
  const affects = [...new Set(rotatable.flatMap((s) => s.affects))].filter((n) => !d.services()[n]?.database);
  return {
    status: 'rotated', total: rotatable.length, rotated: rotatable.map((s) => s.key), failed: [],
    skipped: secrets.filter((s) => !s.rotatable).map((s) => ({ key: s.key, reason: s.note })),
    affects, services: affects.map((service) => ({ service, status: 'recreated' })),
    not_deployed: [], recreate_by_hand: [],
  };
}

// The setup streams (api/setup.py): the lines of a run, by which steps 5 and 6 of
// the wizard decide that it worked.
const STACK_FILES = ['agentic', 'auth', 'caddy', 'codegen', 'inference', 'loadout', 'monitoring', 'storage',
  'studio', 'training', 'voice', 'webui'].map((n) => `compose.${n}.yml`);
const DOCKER_DOWN = 'Cannot connect to the Docker daemon';

const provision = (ok) => sse([
  ...STACK_FILES.flatMap((file, i) => [
    `Pulling ${file}...`,
    ok ? `✓ ${file}` : `✗ ${file}: ${DOCKER_DOWN}`,
    `Progress: ${i + 1}/${STACK_FILES.length}`,
  ]),
  ok ? '✓ All images provisioned'
    : `✗ ${STACK_FILES.length} of ${STACK_FILES.length} stacks failed to pull: ${STACK_FILES.join(', ')}`,
]);

// CORE_STACKS, with some of their services.
const CORE_STACKS = {
  'compose.storage.yml': ['postgres', 'qdrant', 'minio'],
  'compose.auth.yml': ['authentik', 'authentik-worker'],
  'compose.monitoring.yml': ['prometheus', 'grafana'],
  'compose.webui.yml': ['open-webui'],
};

function validate(ok) {
  const checks = Object.entries(CORE_STACKS).flatMap(([file, services]) => [
    `Checking ${file}...`,
    ...(ok ? services.map((s) => `✓ ${s}`) : [`✗ ${file}: compose ps failed: ${DOCKER_DOWN}`]),
  ]);
  const total = 1 + checks.filter((l) => !l.startsWith('Checking')).length;
  const passed = 1 + checks.filter((l) => l.startsWith('✓')).length;
  return sse(['Checking secrets...', '✓ Secrets', ...checks, `Progress: ${passed}/${total}`,
    passed === total ? '✓ Validation complete' : `✗ Validation failed: ${total - passed} of ${total} checks failed`]);
}

// A WAV file of a moment of silence, in bytes that survive as text (all below 128).
function silentWav() {
  const le = (value, bytes) => Array.from({ length: bytes }, (_, i) => String.fromCharCode((value >> (8 * i)) & 0xff)).join('');
  const samples = '\x7f'.repeat(800);   // 0.1 s, 8 kHz, 8 bit, mono
  return `RIFF${le(36 + samples.length, 4)}WAVEfmt ${le(16, 4)}${le(1, 2)}${le(1, 2)}${le(8000, 4)}${le(8000, 4)}`
    + `${le(1, 2)}${le(8, 2)}data${le(samples.length, 4)}${samples}`;
}

// [method, path, normal, unavailable?]. `unavailable` defaults to `normal`.
const ROUTES = [
  // core
  ['GET', '/status', (r) => ({ ...d.status({ now: r.now }), ...activeOf(r.state), switching: r.state.switching }),
    (r) => ({ ...d.statusNoTelemetry(), switching: r.state.switching })],
  ['GET', '/loadouts', (r) => loadoutsOf(r.state), () => ({})],
  ['GET', '/loadouts/catalog', () => d.catalog()],
  ['POST', '/loadouts', (r) => (typeof r.body?.name === 'string' && no.refuseLoadoutWrite('create', r.body.name, r.state))
    || reply(201, { name: 'new-loadout', created: true })],
  ['PUT', '/loadouts/:name', (r) => no.refuseLoadoutWrite('update', r.params.name, r.state, r.body?.version)
    ?? { name: r.params.name, updated: true }],
  ['DELETE', '/loadouts/:name', (r) => no.refuseLoadoutWrite('delete', r.params.name, r.state) ?? { name: r.params.name, deleted: true }],
  ['POST', '/activate/:name', (r) => no.refuseActivation(r.params.name, r.state) ?? (() => {
    if (r.state.holdSwitch) r.state.switching = true;
    return { message: `Switching to '${r.params.name}'`, status: 'switching' };
  })()],
  ['POST', '/stop', (r) => no.refuseStopAll(r.state) ?? { message: 'All services stopped', status: 'stopped' }],
  ['GET', '/schedule', (r) => d.schedule({ now: r.now }), () => error(503, d.SCHEDULE_UNREADABLE)],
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
  ['POST', '/api/assistant/configs/test', (r) => assistant.testNew(r.store, r.body)],
  ['GET', '/api/assistant/discover', () => d.assistantDiscover(), () => ({ servers: [] })],
  ['POST', '/api/assistant/test', (r) => assistant.test(r.store, null, r.body)],
  ['POST', '/api/assistant/chat', () => d.assistantChat()],
  ['POST', '/api/assistant/confirm', () => ({ message: "Switching to 'inference-pair-a'", status: 'switching' })],
  ['POST', '/api/assistant/dismiss', () => ({ dismissed: true })],

  // services
  ['GET', '/api/services', (r) => servicesOf(r.state), () => error(503, d.DOCKER_UNAVAILABLE)],
  ['POST', '/api/services/:name/start', (r) => no.refuseStart(r.params.name, r.state) ?? { name: r.params.name, status: 'starting' }],
  ['POST', '/api/services/:name/stop', (r) => no.refuseStop(r.params.name, r.state) ?? { name: r.params.name, status: 'stopping' }],
  // ?download=1 is the same lines as a text/plain attachment.
  ['GET', '/api/services/:name/logs', (r) => no.refuseLogs(r.params.name, r.query, 'n') ?? logsReply(r, d.logLines()),
    (r) => no.refuseLogs(r.params.name, r.query, 'n') ?? logsReply(r, { logs: [] })],
  ['GET', '/api/services/:name/logs/stream', (r) => no.refuseLogs(r.params.name, r.query, 'tail')
    ?? sse(['2026-11-29T11:00:00.000000000Z INFO stream line one'])],

  // monitor
  ['GET', '/api/metrics/gpu', () => d.metricsGpu(), () => d.metricsGpuNvmlDown()],
  ['GET', '/api/metrics/system', () => d.metricsSystem()],
  ['GET', '/api/metrics/containers', () => d.metricsContainers(),
    () => error(503, 'Prometheus is unreachable; check that the prometheus container is running')],
  ['GET', '/api/metrics/gpu/history', (r) => d.gpuHistory(r.query.get('range') || '1h', r.now),
    () => error(503, 'Prometheus is unreachable; check that the prometheus container is running')],
  ['GET', '/api/metrics/system/history', (r) => d.systemHistory(r.query.get('range') || '1h', r.now),
    () => error(503, 'Prometheus is unreachable; check that the prometheus container is running')],
  ['GET', '/api/alerts', () => d.alerts(), () => []],
  ['GET', '/api/alerts/history', () => d.alertHistory(), () => ({ alerts: [] })],
  ['GET', '/api/alerts/channels', () => d.alertChannels(), () => d.alertChannelsNone()],
  ['POST', '/api/alerts/channels/test', () => d.alertChannelsTest(),
    () => error(409, 'No notification channel is configured (see docs/runbooks/alert-notifications.md)')],
  ['GET', '/api/traces', (r) => d.traces(r.query),
    () => error(503, 'Langfuse API keys are not configured')],

  // expose
  ['GET', '/api/keys', () => d.keys(), () => ({ keys: [], count: 0 })],
  ['POST', '/api/keys/generate', (r) => d.generatedKey(r.query.get('name'), r.query.get('scope'))],
  ['DELETE', '/api/keys/:name', (r) => ({ status: 'deleted', name: r.params.name })],
  ['GET', '/api/mcp/servers', () => d.mcpServers()],
  ['POST', '/api/mcp/test', (r) => d.mcpTest(r.query.get('name'))],
  ['GET', '/api/network', () => d.network(), () => d.networkNoCaddy()],

  // resources
  ['GET', '/api/models/vllm/local', () => d.vllmLocal(), () => ({ models: [], slots: { 'pair-a': null, 'pair-b': null, '4gpu': null } })],
  ['GET', '/api/models/local', () => d.localModels(), () => ({ roots: ['/data/models'], models: [] })],
  ['GET', '/api/models/hf/search', (r) => d.hfSearch(r.query.get('q'))],
  ['POST', '/api/models/vllm/activate', (r) => no.refuseModelActivate(r.body)
    ?? { slot: r.body?.slot, model: r.body?.model, status: 'active' }],
  ['POST', '/api/models/vllm/download', () => ({ status: 'started' })],
  ['GET', '/api/models/vllm/download/status', () => ({}), () => ({})],
  ['POST', '/api/models/vllm/download/cancel', () => error(409, 'No download is in progress')],
  ['DELETE', '/api/models/vllm/incomplete/:name', (r) => no.refuseDeleteIncomplete(r.params.name)
    ?? { status: 'deleted', name: r.params.name }],
  ['POST', '/api/models/local/register', (r) => no.refuseRegister(r.body) ?? {
    name: r.body?.name, status: 'registered', path: r.body?.path,
    warning: d.NOT_MOUNTED,
  }],
  ['POST', '/api/models/load-lora', () => error(501, 'Loading a LoRA is not implemented')],
  ['GET', '/api/storage/summary', () => d.storageSummary(),
    () => ({ partitions: [], collections: { minio: [], qdrant: [], postgres: [], filesystem: [] } })],
  ['GET', '/api/storage/detail', (r) => no.refuseStorageDetail(r.query.get('type'), r.query.get('name'))
    ?? d.storageDetail(r.query.get('type'), r.query.get('name'))],
  ['GET', '/api/storage/buckets', () => ({ buckets: [{ name: 'datasets', size: 4294967296, created: '2026-09-01T00:00:00+00:00' }] }), () => ({ buckets: [] })],
  ['GET', '/api/storage/list', () => ({ files: [{ name: 'train.jsonl', size: 1288490188, is_dir: false, modified: 1763632800 }], path: '/data/datasets/text/formatted' }),
    () => ({ files: [], path: '/data/datasets/text/formatted' })],
  ['GET', '/api/storage/preview', (r) => ({ path: r.query.get('path'), lines: ['{"text": "hello"}'], total_lines: 1 })],
  ['GET', '/api/vectors/collections', () => d.vectorCollections(), () => ({ collections: [] })],
  ['DELETE', '/api/vectors/collections/:name', (r) => no.refuseDeleteCollection(r.params.name)
    ?? { status: 'deleted', collection: r.params.name }],

  // backups (api/backup.py) and the Operations alias
  ['GET', '/api/backup/config', () => d.backupConfig(), () => d.backupConfigNoTimer()],
  ['GET', '/api/backup/history', (r) => {
    const all = d.backupHistory().backups;
    return { backups: all.slice(0, Number(r.query.get('n') || 10)) };
  }, () => ({ backups: [] })],
  ['PATCH', '/api/backup/config', () => error(501, 'The backup schedule is the systemd timer on the host.')],
  ['POST', '/api/backup/run', () => sse(['Running scripts/backup.sh in a helper container...', '✓ Backup complete'])],
  ['GET', '/api/backup/job', () => ({ job: null })],
  ['GET', '/api/backup/job/stream', () => error(404, 'No backup has been started from the API')],
  ['DELETE', '/api/backup/:id', (r) => ({ status: 'deleted', backup_id: r.params.id })],

  // settings
  ['GET', '/api/secrets', () => d.secrets(), () => ({ secrets: [] })],
  ['POST', '/api/secrets/rotate-all', () => rotateAll()],
  ['POST', '/api/secrets/:key/rotate', (r) => ({ status: 'rotated', key: r.params.key, affects: [], services: [] })],
  ['GET', '/api/config', () => d.config(), () => ({ config: [] })],
  ['PATCH', '/api/config/:key', (r) => ({ status: 'updated', key: r.params.key, affects: [], services: [] })],
  ['GET', '/api/stack/images', () => d.stackImages(), () => ({ images: [] })],
  ['POST', '/api/stack/update', () => sse([
    'Pulling images...',
    'Manual update needed: postgres holds a database, so it was not recreated.',
    'Update complete',
  ])],
  ['GET', '/api/stack/update/job', () => ({ job: null })],
  ['GET', '/api/stack/update/job/stream', () => error(404, 'No image update has been started')],
  ['POST', '/api/stack/rollback/:service', (r) => no.refuseRollback(r.params.service) ?? (() => {
    const image = d.stackImages().images.find((i) => i.service === r.params.service);
    const row = no.knownServices()[image.service];
    return {
      status: 'rolled back', service: row.container, compose_file: row.compose_file, compose_service: row.container,
      image: image.image, image_id: image.previous_digest, verified: true,
    };
  })()],
  ['GET', '/api/auth/status', () => d.authStatus(), () => ({ running: false, port: 9100, reason: 'Authentik did not answer; check that it is running' })],

  // admin
  ['GET', '/api/admin/status', () => d.adminStatus(),
    () => error(503, 'AUTHENTIK_TOKEN is not set', { authentik: 'token_not_configured', url: 'https://auth.ai.local' })],
  ['GET', '/api/admin/users', () => d.adminUsers(), () => error(503, d.NO_TOKEN)],
  ['POST', '/api/admin/users', (r) => admin.createUser(r.store, r.body), () => error(503, d.NO_TOKEN)],
  ['PATCH', '/api/admin/users/:id', (r) => admin.updateUser(r.store, r.params.id, r.body), () => error(503, d.NO_TOKEN)],
  ['DELETE', '/api/admin/users/:id', (r) => ({ status: 'deleted', user_id: Number(r.params.id) })],
  ['POST', '/api/admin/users/:id/promote', (r) => ({ status: 'promoted', user_id: Number(r.params.id), role: 'admin', group: 'authentik Admins' })],
  ['POST', '/api/admin/users/:id/demote', (r) => ({ status: 'demoted', user_id: Number(r.params.id), role: 'user' })],
  ['GET', '/api/admin/groups', () => d.adminGroups(), () => error(503, d.NO_TOKEN)],
  ['GET', '/api/admin/oauth2-apps', () => d.adminApps(), () => error(503, d.NO_TOKEN)],
  ['GET', '/api/admin/security-policies', () => d.adminPolicies()],
  ['GET', '/api/admin/auth-logs', () => d.adminLogs(), () => error(503, d.NO_TOKEN)],

  // operations
  ['GET', '/api/operations/health', () => d.opsHealth(), () => d.opsHealthDegraded()],
  ['GET', '/api/operations/services', () => d.opsServices(), () => error(503, d.DOCKER_UNAVAILABLE)],
  ['GET', '/api/operations/diagnostics', () => d.opsDiagnostics()],
  ['GET', '/api/operations/runbook', () => d.opsRunbook()],
  ['GET', '/api/operations/logs', (r) => d.opsLogs(r.query.get('service') || undefined),
    (r) => error(503, `container ${r.query.get('service') || 'loadout-manager'} does not exist on this host`)],
  ['POST', '/api/operations/backup', () => sse(['Running scripts/backup.sh in a helper container...', '✓ Backup complete'])],
  ['POST', '/api/operations/restart-service', (r) => no.refuseRestart(r.body?.service ?? r.query.get('service'), r.state) ?? ({
    status: 'restarted', service: r.body?.service, container: r.body?.service,
    previous_status: 'running', current_status: 'running',
  })],

  // voice
  ['GET', '/api/voice/status', () => d.voiceStatus(), () => reply(503, d.voiceNotReady())],
  ['GET', '/api/voice/voices', () => d.voiceVoices()],
  ['GET', '/api/voice/models', () => d.voiceModels()],
  ['POST', '/api/voice/transcribe', (r) => no.refuseTranscribe(r.state) ?? { text: 'This is a mock transcription.' },
    (r) => no.refuseTranscribe(r.state) ?? error(502, 'Whisper unreachable')],
  ['POST', '/api/voice/synthesize', (r) => no.refuseSynthesize(r.body)
    ?? { __reply: true, status: 200, contentType: 'audio/wav', text: silentWav() },
    (r) => no.refuseSynthesize(r.body) ?? error(502, 'Piper unreachable')],

  // training
  ['GET', '/api/training/status', () => d.trainingStatus()],
  ['POST', '/api/training/start', () => error(501, 'Cannot start a training job from the API.')],
  ['POST', '/api/training/stop', () => error(501, 'Cannot stop a training job from the API.')],
  ['POST', '/api/training/export', () => error(501, 'Cannot export a checkpoint from the API.')],

  // first-boot wizard
  // A running system has finished the wizard; a test for the wizard overrides this.
  ['GET', '/api/setup/status', () => ({ complete: true, source: 'flag', flag_path: '/data/.setup-complete' })],
  ['POST', '/api/setup/probe', () => d.setupProbe()],
  ['POST', '/api/setup/recommend', () => d.setupRecommend()],
  ['POST', '/api/setup/generate-secrets', () => d.setupSecrets()],
  ['GET', '/api/setup/network', () => ({ caddy_enabled: true })],
  ['POST', '/api/setup/network', (r) => ({
    wireguard_pubkey: 'mock-wireguard-public-key=',
    caddy_enabled: r.body?.enable_caddy !== false,
  })],
  ['POST', '/api/setup/provision', () => provision(true), () => provision(false)],
  ['POST', '/api/setup/validate', () => validate(true), () => validate(false)],
  ['POST', '/api/setup/complete', () => ({ status: 'complete' })],
  ['DELETE', '/api/setup/completion-flag', () => ({ status: 'deleted' })],
].map(([method, path, normal, unavailable]) => ({ method, path, ...compile(path), normal, unavailable: unavailable || normal }));

// Not served by the backend (the UI asks for them anyway; see the tests that name them).
// /api/storage/buckets/:bucket.

export function createMockApi({
  mode = 'normal', overrides = {}, now = Date.now(),
  role = 'admin', disabledServices = [], switching = false, holdSwitch = false, activeProfile,
  unusableKeys = [], badSettings = {}, missingSettings = {},
} = {}) {
  if (!MODES.includes(mode)) throw new Error(`unknown mock API mode: ${mode}`);
  if (activeProfile !== undefined && activeProfile !== null && !d.PROFILES[activeProfile]) {
    throw new Error(`unknown loadout: ${activeProfile}`);
  }
  // what the backend is doing (the refusals read it as req.state)
  const state = {
    mode, switching, holdSwitch, disabled: [...disabledServices],
    active: activeProfile === undefined ? d.status().active_profile : activeProfile,
    activeSet: activeProfile !== undefined,
  };
  const store = { unusableKeys, badSettings, missingSettings };   // per-instance state for the stateful mocks (assistant configs)
  const calls = [];       // { method, path, query, body }
  const unmocked = [];    // "METHOD /path" with no route
  let inflight = 0;

  async function respond(method, rawUrl, bodyText) {
    const url = new URL(rawUrl, 'http://localhost:8800');
    const path = url.pathname;
    let body = bodyText;
    try { body = bodyText ? JSON.parse(bodyText) : undefined; } catch { /* leave as text (FormData etc.) */ }
    const req = { method, path, query: url.searchParams, body, now, params: {}, store, state };
    calls.push({ method, path, query: url.search, body });

    if (state.mode === 'network') throw new TypeError('Failed to fetch');

    const key = `${method} ${path}`;
    let result;
    const route = ROUTES.find((rt) => rt.method === method && rt.re.test(path));
    if (state.mode === '401' || state.mode === '500') {
      result = FAILURES[state.mode]();
      if (!route && !overrides[key]) unmocked.push(key);
    } else if (no.checkRole(req, role)) {
      // api/access.py runs before any route
      result = no.checkRole(req, role);
    } else if (overrides[key]) {
      result = overrides[key](req);
    } else if (route) {
      const m = route.re.exec(path);
      route.names.forEach((n, i) => { req.params[n] = decodeURIComponent(m[i + 1]); });
      result = no.checkLimits(req) ?? no.checkTraceFilters(req)
        ?? (state.mode === 'unavailable' ? route.unavailable : route.normal)(req);
    } else {
      unmocked.push(key);
      result = error(404, 'Not Found');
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
          location: result.location,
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
    const { status, contentType, text, location } = await handle(method, url, bodyText);
    if (location) {
      if ((init.redirect || request?.redirect) !== 'manual') throw new TypeError('Failed to fetch');
      return opaqueRedirect();
    }
    return new Response(text, { status, headers: { 'Content-Type': contentType } });
  };

  return {
    get mode() { return state.mode; },
    setMode(next) { state.mode = next; },
    // A loadout switch is running (true) or has ended (false).
    get switching() { return state.switching; },
    setSwitching(next) { state.switching = Boolean(next); },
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
        const { status, contentType, text, location } = await handle(request.method(), request.url(), request.postData() || undefined);
        await route.fulfill(location ? { status, headers: { Location: location } } : { status, contentType, body: text });
      } catch {
        await route.abort('connectionrefused');
      }
    },
  };
}

// What a browser's fetch gives for a redirect it was told not to follow. A Response
// cannot be built with status 0, so the fields are laid over one.
function opaqueRedirect() {
  return Object.defineProperties(new Response(null), {
    type: { value: 'opaqueredirect' },
    status: { value: 0 },
    ok: { value: false },
  });
}

// The URLs the UI sends to the backend (the same list vite.config.js proxies).
export const isApiPath = (pathname) =>
  pathname.startsWith('/api/') || /^\/(status|loadouts|activate|stop|schedule|health)(\/|$)/.test(pathname);
