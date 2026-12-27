// Custom loadouts (/loadouts) and the loadout assistant (/api/assistant).
// Errors throw with the backend's reason: 422s carry {message, errors[]}.
import { formatDetail } from './apiErrors.js';
import { withSaveLimit } from './saveLimit.js';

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
    if (detail?.code) err.code = detail.code;
    throw err;
  }
  return body;
}

export const getCatalog = () => call('/loadouts/catalog');

// call() for a save that must not keep its dialog locked (utils/saveLimit.js).
const save = (url, options) => withSaveLimit((signal) => call(url, { ...options, signal }));

export const createLoadout = (name, spec) =>
  save('/loadouts', { method: 'POST', body: JSON.stringify({ name, ...spec }) });

export const updateLoadout = (name, spec) =>
  save(`/loadouts/${encodeURIComponent(name)}`, { method: 'PUT', body: JSON.stringify(spec) });

export const deleteLoadout = (name) =>
  call(`/loadouts/${encodeURIComponent(name)}`, { method: 'DELETE' });

// The scheduled switches: {schedule, timezone}. `signal` is the poll's (utils/poll.js).
export async function getSchedule({ signal } = {}) {
  const body = await call('/schedule', { signal });
  signal?.throwIfAborted(); // no body in time: not "not a schedule"
  if (!Array.isArray(body?.schedule)) throw new Error('the answer is not a schedule');
  return body;
}

export const getAssistantConfig = () => call('/api/assistant/config');

export const saveAssistantConfig = (cfg) =>
  call('/api/assistant/config', { method: 'PUT', body: JSON.stringify(cfg) });

// Saved configs (one active). Every one of these answers with the assistant's
// current state, the active config plus the `configs` list; no key is ever in it.
const configUrl = (name) => `/api/assistant/configs/${encodeURIComponent(name)}`;

export const createAssistantConfig = (cfg) =>
  call('/api/assistant/configs', { method: 'POST', body: JSON.stringify(cfg) });

export const updateAssistantConfig = (name, cfg) =>
  call(configUrl(name), { method: 'PUT', body: JSON.stringify(cfg) });

export const deleteAssistantConfig = (name) => call(configUrl(name), { method: 'DELETE' });

export const activateAssistantConfig = (name) => call(`${configUrl(name)}/activate`, { method: 'POST' });

// Try the form's unsaved fields as Save would store them in config `name`, or, with
// name null, as Create would store a new one (no saved key). Saves nothing.
export const testAssistantConfig = (name, cfg) =>
  call(name ? `${configUrl(name)}/test` : '/api/assistant/configs/test',
    { method: 'POST', body: JSON.stringify(cfg || {}) });

export const discoverAssistantServers = () => call('/api/assistant/discover');

export const testAssistantBackend = (cfg) =>
  call('/api/assistant/test', { method: 'POST', body: JSON.stringify(cfg || {}) });

// api/assistant.py MAX_MESSAGE_CHARS: a longer new message is refused.
export const MAX_MESSAGE_CHARS = 8000;

export const assistantChat = (messages) =>
  call('/api/assistant/chat', { method: 'POST', body: JSON.stringify({ messages }) });

// The assistant only proposes switches/stops; these run or drop one after the user decides.
export const confirmAssistantAction = (id) =>
  call('/api/assistant/confirm', { method: 'POST', body: JSON.stringify({ id }) });

export const dismissAssistantAction = (id) =>
  call('/api/assistant/dismiss', { method: 'POST', body: JSON.stringify({ id }) });
