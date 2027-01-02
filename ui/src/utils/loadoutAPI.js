// Custom loadouts (/loadouts) and the loadout assistant (/api/assistant).
// Errors throw with the backend's reason: 422s carry {message, errors[]}.
import { formatDetail } from './apiErrors.js';
import { SAVE_TIMEOUT_MS, withSaveLimit } from './saveLimit.js';

async function call(url, options = {}) {
  const response = await fetch(url, {
    ...options,
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
  });
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = body?.detail;
    let message = `HTTP ${response.status}`;
    // A loadout's own problems are a list of strings, one per line; anything
    // else (a message, a request validation list) reads as formatDetail gives it.
    if (Array.isArray(detail?.errors) && detail.errors.length
        && detail.errors.every((e) => typeof e === 'string')) message = detail.errors.join('\n');
    else message = formatDetail(detail) || message;
    const err = new Error(message);
    err.status = response.status;
    if (body?.detail == null) err.noDetail = true; // a gateway's own 502/504: apiErrors.js noAnswer
    if (detail?.code) err.code = detail.code;
    throw err;
  }
  return body;
}

export const getCatalog = () => call('/loadouts/catalog');

// call() for a short action that must not keep its button busy for ever
// (utils/saveLimit.js): saves, deletes, the assistant's tests and Confirm. Not
// for the chat, whose answer can take as long as the model's own timeout.
const save = (url, options, ms, unknown) => withSaveLimit((signal) => call(url, { ...options, signal }), ms, unknown);

// The editor is locked while it reads this, so it has the same limit.
export const getLoadouts = () => save('/loadouts', {}, undefined, 'Nothing was changed.');

export const createLoadout = (name, spec) =>
  save('/loadouts', { method: 'POST', body: JSON.stringify({ name, ...spec }) });

export const updateLoadout = (name, spec) =>
  save(`/loadouts/${encodeURIComponent(name)}`, { method: 'PUT', body: JSON.stringify(spec) });

export const deleteLoadout = (name) =>
  save(`/loadouts/${encodeURIComponent(name)}`, { method: 'DELETE' });

// The scheduled switches: {schedule, timezone}. `signal` is the poll's (utils/poll.js).
export async function getSchedule({ signal } = {}) {
  const body = await call('/schedule', { signal });
  signal?.throwIfAborted(); // no body in time: not "not a schedule"
  if (!Array.isArray(body?.schedule)) throw new Error('the answer is not a schedule');
  return body;
}

export const getAssistantConfig = () => call('/api/assistant/config');

export const saveAssistantConfig = (cfg) =>
  save('/api/assistant/config', { method: 'PUT', body: JSON.stringify(cfg) });

// Saved configs (one active). Every one of these answers with the assistant's
// current state, the active config plus the `configs` list; no key is ever in it.
const configUrl = (name) => `/api/assistant/configs/${encodeURIComponent(name)}`;

export const createAssistantConfig = (cfg) =>
  save('/api/assistant/configs', { method: 'POST', body: JSON.stringify(cfg) });

export const updateAssistantConfig = (name, cfg) =>
  save(configUrl(name), { method: 'PUT', body: JSON.stringify(cfg) });

export const deleteAssistantConfig = (name) => save(configUrl(name), { method: 'DELETE' });

export const activateAssistantConfig = (name) => save(`${configUrl(name)}/activate`, { method: 'POST' });

// A test changes nothing: what a test given up on says (utils/saveLimit.js).
export const TEST_UNKNOWN = 'The test gave no result; nothing was saved.';

// The limit for a test. OpenAI-style servers and Anthropic are asked for their
// models (5 s on the server); Bedrock is sent one short message, which may take
// as long as the config's timeout_s (api/assistant.py probe): that, and a margin.
export const assistantTestLimit = (provider, timeoutS) => (provider === 'bedrock'
  ? Math.max(SAVE_TIMEOUT_MS, ((Number(timeoutS) || 120) + 15) * 1000)
  : SAVE_TIMEOUT_MS);

// Try the form's unsaved fields as Save would store them in config `name`, or, with
// name null, as Create would store a new one (no saved key). Saves nothing.
// `timeoutS`: the config's timeout_s, for a Bedrock test's limit.
export const testAssistantConfig = (name, cfg, timeoutS) =>
  save(name ? `${configUrl(name)}/test` : '/api/assistant/configs/test',
    { method: 'POST', body: JSON.stringify(cfg || {}) },
    assistantTestLimit(cfg?.provider, timeoutS), TEST_UNKNOWN);

export const discoverAssistantServers = () => call('/api/assistant/discover');

export const testAssistantBackend = (cfg, timeoutS) =>
  save('/api/assistant/test', { method: 'POST', body: JSON.stringify(cfg || {}) },
    assistantTestLimit(cfg?.provider, timeoutS), TEST_UNKNOWN);

// api/assistant.py MAX_MESSAGE_CHARS: a longer new message is refused.
export const MAX_MESSAGE_CHARS = 8000;

export const assistantChat = (messages) =>
  call('/api/assistant/chat', { method: 'POST', body: JSON.stringify({ messages }) });

// The assistant only proposes switches/stops; these run or drop one after the user decides.
// Confirm answers once the switch or stop has been started, not when it is done.
export const confirmAssistantAction = (id) =>
  save('/api/assistant/confirm', { method: 'POST', body: JSON.stringify({ id }) });

export const dismissAssistantAction = (id) =>
  save('/api/assistant/dismiss', { method: 'POST', body: JSON.stringify({ id }) });
