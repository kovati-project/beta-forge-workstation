/**
 * Operations API Client
 * Wrapper for system operations and maintenance endpoints
 */

import { withBase } from './basePath.js';
import { apiError, errorDetail, unavailableFrom } from './apiErrors';
import { fetchWithProgress } from './progress.js';
import { readSSE } from './sse';

// A streamed action (backup, image update) answers 200 once it starts; whether it
// worked is its last line. Resolves with the lines, rejects with the failure line.
async function streamedResult(res, label, isSuccess, onLine) {
  if (!res.ok) throw await apiError(res, `${label}: ${res.status}`);
  const lines = await readSSE(res, onLine);
  const last = lines[lines.length - 1];
  if (last === undefined) throw new Error(`${label}: the stream ended without a result`);
  if (!isSuccess(last)) throw new Error(last.replace(/^✗\s*/, ''));
  return { message: last, lines };
}

export const operationsAPI = {
  async getHealth() {
    const res = await fetch('/api/operations/health');
    if (!res.ok) throw new Error(`Health: ${res.status}`);
    return res.json();
  },

  async getServices() {
    const res = await fetch('/api/operations/services');
    if (!res.ok) {
      // 503 when Docker cannot be queried (#289; was 200 {available: false}).
      const down = await unavailableFrom(res, { services: [] });
      if (down) return down;
      throw new Error(`Services: ${res.status}`);
    }
    return res.json();
  },

  // `service` is a compose service or container name; the container name is
  // unambiguous (two compose services are both called "postgres").
  // `onProgress` gets a line while the restart waits for a database.
  async restartService(service, onProgress, signal) {
    const res = await fetchWithProgress('/api/operations/restart-service', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ service }),
      signal,
    }, onProgress);
    if (!res.ok) throw await apiError(res, `Restart: ${res.status}`);
    return res.json();
  },

  // Pull the latest images and recreate the running non-GPU services whose image
  // changed (POST /api/stack/update). POST /api/operations/system-update is 501:
  // OS and driver updates are not run from the API.
  // `onLine` gets every line, also when the update then fails.
  async triggerImageUpdate(onLine) {
    const res = await fetch('/api/stack/update', { method: 'POST' });
    return streamedResult(res, 'Update', (last) => last === 'Update complete', onLine);
  },

  async runDiagnostics() {
    const res = await fetch('/api/operations/diagnostics');
    if (!res.ok) throw new Error(`Diagnostics: ${res.status}`);
    return res.json();
  },

  async getRunbook() {
    const res = await fetch('/api/operations/runbook');
    if (!res.ok) throw new Error(`Runbook: ${res.status}`);
    return res.json();
  },

  async getLogs(service = null, limit = 50) {
    const url = new URL(withBase('/api/operations/logs'), window.location.origin);
    if (service) url.searchParams.set('service', service);
    url.searchParams.set('limit', limit);

    const res = await fetch(url);
    if (!res.ok) {
      // 503 when Docker cannot be queried or the container does not exist.
      const down = await unavailableFrom(res, { logs: [] });
      if (down) return down;
      throw new Error(await errorDetail(res, `Logs: ${res.status}`));
    }
    return res.json();
  },
};
