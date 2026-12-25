// Start/stop of one service (POST /api/services/{name}/start|stop), at most one
// action per service at a time in this tab. The backend does not refuse a second
// request while the first is running, and a button's own state is lost when it is
// remounted (a collapsed group, another page), so the guard lives here.

import { fetchWithProgress } from './progress.js';

// The longest the backend takes is a `compose up` bounded by LOADOUT_UP_TIMEOUT
// (300 s), run twice when it has to remove an orphan container. After this the
// service is released; the server may still be working on it. A start that waits
// for a database says so every few seconds, and each such line starts the time
// again.
export const SERVICE_ACTION_TIMEOUT_MS = 11 * 60 * 1000;

const inFlight = new Set();

// The last progress line of each start in flight, kept here for the same reason
// as the guard: a remounted card shows it again.
const progress = new Map();
const listeners = new Set();

function setProgress(name, line) {
  if (line === null) {
    if (!progress.delete(name)) return;
  } else {
    progress.set(name, line);
  }
  listeners.forEach((listener) => listener());
}

export const serviceProgress = (name) => progress.get(name) ?? null;

export function subscribeServiceProgress(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

async function post(name, action) {
  const abort = new AbortController();
  let timer;
  const restartTimer = () => {
    clearTimeout(timer);
    timer = setTimeout(() => abort.abort(), SERVICE_ACTION_TIMEOUT_MS);
  };
  const onProgress = (line) => {
    restartTimer();
    setProgress(name, line);
  };
  restartTimer();
  try {
    return await fetchWithProgress(`/api/services/${name}/${action}`, { method: 'POST', signal: abort.signal },
      action === 'start' ? onProgress : undefined);
  } catch (error) {
    if (!abort.signal.aborted) throw error;
    throw new Error(`no answer after ${SERVICE_ACTION_TIMEOUT_MS / 60000} minutes; the server may still be working on it`, { cause: error });
  } finally {
    clearTimeout(timer);
    setProgress(name, null);
  }
}

// Runs `fn(send)` while holding `name`, where send('start' | 'stop') resolves to
// the Response; a restart sends both under one hold. Resolves false, without
// calling fn, when an action on that service is already running.
export async function withService(name, fn) {
  if (inFlight.has(name)) return false;
  inFlight.add(name);
  try {
    await fn((action) => post(name, action));
    return true;
  } finally {
    inFlight.delete(name);
  }
}
