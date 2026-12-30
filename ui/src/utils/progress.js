// Rollback, Operations restart and a service start can wait minutes for a
// database. With `onProgress`, the API is asked to stream that wait
// (loadout-manager/api/progress.py) and each line is passed to it.
//
// Resolves to a Response that reads like the plain one either way: a streamed
// outcome carries the status and body the request would otherwise have answered
// with. An action that does not wait is not streamed at all.

import { readSSE } from './sse.js';

export const CONNECTION_LOST = 'the connection was lost before the result came; the server may still be working on it';

export async function fetchWithProgress(url, init, onProgress) {
  if (!onProgress) return fetch(url, init);
  const res = await fetch(url, {
    ...init,
    headers: { ...init?.headers, Accept: 'text/event-stream, application/json' },
  });
  if (!res.headers?.get('content-type')?.startsWith('text/event-stream')) return res;

  let result = null;
  // The request got through; its answer did not: it may have been done
  // (`unanswered`, apiErrors.js noAnswer).
  const lost = (cause) => Object.assign(new Error(CONNECTION_LOST, { cause }), { unanswered: true });
  try {
    await readSSE(res, (line, event) => {
      if (event === 'result') result = JSON.parse(line);
      else onProgress(line);
    });
  } catch (error) {
    if (!result) throw lost(error);
  }
  if (!result) throw lost();
  return new Response(JSON.stringify(result.body ?? { detail: result.detail }), {
    status: result.status,
    headers: { 'Content-Type': 'application/json' },
  });
}
