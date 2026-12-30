// Stateful mock of the loadout assistant's saved configs (main.py /api/assistant/*).
// The state lives in the mock API instance (`store`), so one test or screenshot
// run sees its own creates, edits and activations, and nothing leaks between runs.
// Like the backend, it never returns an API key: `api_key_set` and
// `api_key_unusable` only. createMockApi's `unusableKeys` names configs whose
// stored key cannot be sent; `badSettings` ({name: [field, ...]}) the settings of
// a config that the file holds with a wrong type, and `missingSettings` (same
// shape) those it lacks, reported in `problems` until a save sets them.

import { isHosted } from '../../src/utils/assistantProviders.js';

const fail = (status, message) => ({ __reply: true, status, body: { detail: { message } } });

const MANAGED = ['axolotl', 'comfyui', 'vllm-4gpu', 'vllm-embed', 'vllm-pair-a'];
const NAME = /^[a-z0-9][a-z0-9._-]{0,39}$/;
const REGION = /^[a-z]{2}(-[a-z]+)+-[0-9]{1,2}$/;
const COMMON = ['provider', 'model', 'api_key', 'runs_on', 'timeout_s'];
const FIELDS = { openai: ['base_url'], anthropic: ['base_url'], bedrock: ['region', 'auth'] };

const defaults = (provider) => ({
  provider, model: '', api_key: '', runs_on: 'auto', timeout_s: 120,
  ...(provider === 'openai' ? { base_url: 'http://vllm-4gpu:8000/v1' } : {}),
  ...(provider === 'anthropic' ? { base_url: 'https://api.anthropic.com' } : {}),
  ...(provider === 'bedrock' ? { region: '', auth: 'aws' } : {}),
});

// As api/assistant.py _sendable_key.
// eslint-disable-next-line no-control-regex -- control characters are what it looks for
const sendable = (key) => !/[^\x01-\x09\x0e-\x7f]|[ \t]$/.test(key);

// What the real API holds after the first install plus two hosted configs.
function init(unusableKeys, badSettings, missingSettings) {
  const st = {
    active: 'default',
    configs: {
      default: { ...defaults('openai'), model: 'qwen3.8-27b' },
      claude: { ...defaults('anthropic'), model: 'claude-sonnet-5-5', api_key: 'sk-ant-mock' },
      bedrock: { ...defaults('bedrock'), region: 'us-east-1', auth: 'api_key', api_key: 'mock-bedrock-key',
        model: 'us.anthropic.claude-sonnet-5-5-v1:0' },
    },
  };
  for (const name of unusableKeys) st.configs[name].api_key = 'mock-unusable-k\u00e9y';
  st.bad = {};
  for (const [kind, settings] of [['invalid', badSettings], ['missing', missingSettings]]) {
    for (const [n, fields] of Object.entries(settings)) {
      st.bad[n] = [...(st.bad[n] ?? []), ...fields.map((field) => ({ field, kind }))];
    }
  }
  return st;
}

const store = (s) => (s.assistant ??= init(s.unusableKeys ?? [], s.badSettings ?? {}, s.missingSettings ?? {}));

// As api/assistant.py field_problem, missing_problem and NOT_USABLE.
const problem = ({ field, kind }) => ({
  field, kind,
  message: kind === 'missing' ? `The saved config has no ${field}; enter ${field} again and save`
    : `The saved ${field} is not valid, so it is not used; enter ${field} again and save`,
});
const NOT_USABLE = 'The assistant config has a setting that is not valid (see the assistant settings); fix it and save before using this config';

const endpoint = (c) => (c.provider === 'bedrock' ? (c.region ? `bedrock-runtime.${c.region}.amazonaws.com` : '') : c.base_url);

const publicConfig = (name, c, bad = []) => {
  const { api_key: key, ...rest } = c;
  for (const { field } of bad) rest[field] = defaults(c.provider)[field];      // shown as its default, as the API does
  return { name, ...rest, api_key_set: !!key && sendable(key), api_key_unusable: !sendable(key), hosted: isHosted(c.provider, c.base_url), endpoint: endpoint(c), problems: bad.map(problem) };
};

// The bad settings of `name` that a save or Test of `body` leaves bad.
const stillBad = (st, name, body, cfg) => (st.bad[name] ?? []).filter(({ field }) => !(field in body) && field in cfg);
const ENDPOINT_FIELDS = ['base_url', 'region', 'auth'];
const badEndpoint = (st, name) => (st.bad[name] ?? []).some(({ field }) => ENDPOINT_FIELDS.includes(field));

function self(c) {
  if (isHosted(c.provider, c.base_url)) return { service: null, reason: `${c.provider} is a hosted provider, not a managed service` };
  const m = /\/\/(vllm-[a-z0-9-]+)[:/]/.exec(c.base_url);
  return m ? { service: m[1], reason: `${m[1]} is the managed container ${m[1]}` } : { service: null, reason: 'not a managed service' };
}

const REFUSAL = (svc) => `Refused: the assistant is served by '${svc}' (compose.inference.yml). Every loadout switch or stop takes down all managed stacks, which would stop the assistant itself.`;

export function state(s, name) {
  const st = store(s);
  const n = name || st.active;
  const c = st.configs[n];
  const me = self(c);
  return {
    ...publicConfig(n, c, st.bad[n]), self: me, can_switch: !me.service, switch_refusal: me.service ? REFUSAL(me.service) : null,
    managed_services: MANAGED, providers: ['openai', 'anthropic', 'bedrock'],
    configs: Object.entries(st.configs).sort(([a], [b]) => (a < b ? -1 : 1))
      .map(([k, v]) => ({ ...publicConfig(k, v, st.bad[k]), active: k === st.active })),
  };
}

const endpointId = (c) => (c.provider === 'bedrock' ? ['bedrock', c.region, c.auth] : [c.provider, c.base_url]).join('|');

// Same rules as api/assistant.py _merge, trimmed to what the UI can get wrong.
// `badEndpoint`: a setting the stored key is bound to is invalid, so no update keeps the key.
function merge(base, update, badEndpoint = false) {
  const provider = update.provider ?? base.provider;
  if (!FIELDS[provider]) return { error: 'provider must be one of openai, anthropic, bedrock' };
  const c = provider === base.provider ? { ...base } : { ...defaults(provider), runs_on: base.runs_on, timeout_s: base.timeout_s };
  const unknown = Object.keys(update).filter((k) => !COMMON.includes(k) && !FIELDS[provider].includes(k));
  if (unknown.length) return { error: `unknown setting(s) ${JSON.stringify(unknown)} for provider '${provider}'` };
  c.provider = provider;
  if (typeof update.api_key === 'string' && !sendable(update.api_key.trim())) {
    return { error: 'api_key holds a character that cannot be sent in an HTTP header, such as an accented letter or a curly quote; enter it again' };
  }
  for (const k of [...COMMON, ...FIELDS[provider]]) {
    if (k in update && update[k] !== null) c[k] = typeof update[k] === 'string' ? update[k].trim() : update[k];
  }
  if (provider === 'bedrock') {
    if (!REGION.test(c.region || '')) return { error: 'region must be an AWS region name such as us-east-1 or eu-central-1' };
    if (c.auth === 'aws') c.api_key = '';
  }
  if ((badEndpoint || endpointId(c) !== endpointId(base)) && (update.api_key ?? null) === null) c.api_key = '';
  // A key that cannot be sent stays until it is replaced or cleared.
  if (!sendable(base.api_key) && (update.api_key ?? null) === null) c.api_key = base.api_key;
  return { cfg: c };
}

export function create(s, body) {
  const st = store(s);
  const { name, activate, ...rest } = body || {};
  if (typeof name !== 'string' || !NAME.test(name)) return fail(422, 'name must be 1-40 characters: lowercase letters, digits, \'.\', \'_\' or \'-\', starting with a letter or digit');
  if (st.configs[name]) return fail(409, `A config named '${name}' already exists`);
  const { cfg, error } = merge(defaults('openai'), rest);
  if (error) return fail(422, error);
  st.configs[name] = cfg;
  if (activate) st.active = name;
  return state(s);
}

export function update(s, name, body) {
  const st = store(s);
  if (!st.configs[name]) return fail(404, `No saved config named '${name}'`);
  const { cfg, error } = merge(st.configs[name], body || {}, badEndpoint(st, name));
  if (error) return fail(422, error);
  st.configs[name] = cfg;
  st.bad[name] = stillBad(st, name, body || {}, cfg);
  return state(s);
}

export function remove(s, name) {
  const st = store(s);
  if (!st.configs[name]) return fail(404, `No saved config named '${name}'`);
  if (name === st.active) return fail(409, `'${name}' is the active config; activate another one first`);
  delete st.configs[name];
  delete st.bad[name];
  return state(s);
}

export function activate(s, name) {
  const st = store(s);
  if (!st.configs[name]) return fail(404, `No saved config named '${name}'`);
  st.active = name;
  return state(s);
}

// The answer to a Test of `cfg`. Like the real API, a hosted provider with no key fails.
function probe(cfg) {
  const shown = { provider: cfg.provider, endpoint: endpoint(cfg), base_url: cfg.base_url ?? null };
  const unusable = !sendable(cfg.api_key);
  const key = unusable ? '' : cfg.api_key;      // what a request would carry
  if (cfg.provider === 'bedrock') {
    if (cfg.auth === 'api_key' && !key) {
      return { ok: false, ...shown, error: unusable ? 'The stored API key cannot be used; enter it again.' : 'No Bedrock API key is set for this config.' };
    }
    if (!cfg.model) return { ok: false, ...shown, error: 'Enter a model or inference profile ID to test Bedrock: the test sends one short message to it' };
    return { ok: true, ...shown, models: [cfg.model] };
  }
  if (cfg.provider === 'anthropic' && isHosted(cfg.provider, cfg.base_url) && !key) {
    return { ok: false, ...shown, error: 'api.anthropic.com returned HTTP 401 (the key or credentials were refused)' };
  }
  if (cfg.provider === 'anthropic') return { ok: true, ...shown, models: ['claude-opus-5-5', 'claude-sonnet-5-5', 'claude-haiku-5-5'] };
  return { ok: true, ...shown, models: ['qwen3.8-27b'] };
}

// Test: the saved config with the form's fields laid over it; nothing is saved.
export function test(s, name, body) {
  const st = store(s);
  const n = name || st.active;
  if (!st.configs[n]) return fail(404, `No saved config named '${n}'`);
  const { cfg, error } = merge(st.configs[n], body || {}, badEndpoint(st, n));
  if (error) return fail(422, error);
  if (stillBad(st, n, body || {}, cfg).length) {
    return { ok: false, provider: cfg.provider, endpoint: endpoint(cfg), base_url: cfg.base_url ?? null, error: NOT_USABLE };
  }
  return probe(cfg);
}

// Test of a config not created yet: the form over the defaults, as create does.
export function testNew(s, body) {
  const { cfg, error } = merge(defaults('openai'), body || {});
  return error ? fail(422, error) : probe(cfg);
}
