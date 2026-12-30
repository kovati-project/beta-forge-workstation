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
export const NO_ANSWER = `no answer after ${SERVICE_ACTION_TIMEOUT_MS / 60000} minutes; the server may still be working on it`;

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

// Runs `fn(signal, heard)` and aborts it after SERVICE_ACTION_TIMEOUT_MS without
// an answer. `heard(line)` passes a progress line to `onLine` and starts the time
// again.
async function withIdleTimeout(fn, onLine) {
  const abort = new AbortController();
  let timer;
  const restartTimer = () => {
    clearTimeout(timer);
    timer = setTimeout(() => abort.abort(), SERVICE_ACTION_TIMEOUT_MS);
  };
  restartTimer();
  try {
    return await fn(abort.signal, (line) => {
      restartTimer();
      onLine(line);
    });
  } catch (error) {
    if (!abort.signal.aborted) throw error;
    // as in utils/saveLimit.js: it may have been done (apiErrors.js noAnswer)
    const unknown = new Error(NO_ANSWER, { cause: error });
    unknown.unanswered = true;
    throw unknown;
  } finally {
    clearTimeout(timer);
  }
}

async function post(name, action) {
  try {
    return await withIdleTimeout(
      (signal, heard) => fetchWithProgress(`/api/services/${name}/${action}`, { method: 'POST', signal },
        action === 'start' ? heard : undefined),
      (line) => setProgress(name, line),
    );
  } finally {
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

// Operations restart and Stack rollback can wait minutes too, and their page can
// be left meanwhile: what is running (with its latest line) and the outcomes no
// page has shown yet are kept here. `scope` names the page's kind of action.
// The snapshot is replaced, never changed, so a component can subscribe to it.
let pageActions = { running: new Map(), finished: [] };
let outcomeId = 0;

function setPageActions(next) {
  pageActions = { ...pageActions, ...next };
  listeners.forEach((listener) => listener());
}

const actionKey = (scope, name) => `${scope}:${name}`;

// The Tools page's restarts, by the service's name on that page. A scope of its
// own: the Operations page shows the outcomes of its own restarts ('restart').
export const TOOLS_RESTART = 'tools-restart';

export const pageActionsSnapshot = () => pageActions;
export const isPageActionRunning = (snapshot, scope, name) => snapshot.running.has(actionKey(scope, name));
export const pageActionProgress = (snapshot, scope, name) => snapshot.running.get(actionKey(scope, name)) || null;
// The name of a running action of `scope`, or null: for a kind that runs one at a time.
export function runningPageAction(snapshot, scope) {
  const prefix = actionKey(scope, '');
  const key = [...snapshot.running.keys()].find((k) => k.startsWith(prefix));
  return key === undefined ? null : key.slice(prefix.length);
}

// Runs `run(onProgress, signal)` and keeps what it resolves to (or throws) until
// takeOutcomes() hands it to a page. Does nothing when it is already running. It
// is given up on like a start, so a dead connection does not leave it busy.
export async function runPageAction(scope, name, run) {
  const key = actionKey(scope, name);
  if (pageActions.running.has(key)) return;
  const setLine = (line) => setPageActions({ running: new Map(pageActions.running).set(key, line) });
  setLine('');
  outcomeId += 1;
  const outcome = { id: outcomeId, scope, name };
  try {
    outcome.value = await withIdleTimeout((signal, heard) => run(heard, signal), setLine);
  } catch (error) {
    outcome.error = error;
  }
  outcome.finishedAt = new Date();
  const running = new Map(pageActions.running);
  running.delete(key);
  setPageActions({ running, finished: [...pageActions.finished, outcome] });
}

// The outcomes of `scope` not shown yet, oldest first; each is handed out once.
export function takeOutcomes(scope) {
  const taken = pageActions.finished.filter((o) => o.scope === scope);
  if (taken.length) setPageActions({ finished: pageActions.finished.filter((o) => o.scope !== scope) });
  return taken;
}
