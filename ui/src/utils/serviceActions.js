// Start/stop of one service (POST /api/services/{name}/start|stop), at most one
// action per service at a time in this tab. The backend does not refuse a second
// request while the first is running, and a button's own state is lost when it is
// remounted (a collapsed group, another page), so the guard lives here.

// The longest the backend takes is a `compose up` bounded by LOADOUT_UP_TIMEOUT
// (300 s), run twice when it has to remove an orphan container. After this the
// service is released; the server may still be working on it.
export const SERVICE_ACTION_TIMEOUT_MS = 11 * 60 * 1000;

const inFlight = new Set();

async function post(name, action) {
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), SERVICE_ACTION_TIMEOUT_MS);
  try {
    return await fetch(`/api/services/${name}/${action}`, { method: 'POST', signal: abort.signal });
  } catch (error) {
    if (!abort.signal.aborted) throw error;
    throw new Error(`no answer after ${SERVICE_ACTION_TIMEOUT_MS / 60000} minutes; the server may still be working on it`, { cause: error });
  } finally {
    clearTimeout(timer);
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
