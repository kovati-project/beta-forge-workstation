/**
 * Operations API Client
 * Wrapper for system operations and maintenance endpoints
 */

import { withBase } from './basePath.js';
import { errorDetail } from './apiErrors';
import { readSSE } from './sse';

// A streamed action (backup, image update) answers 200 once it starts; whether it
// worked is its last line. Resolves with the lines, rejects with the failure line.
async function streamedResult(res, label, isSuccess) {
  if (!res.ok) throw new Error(await errorDetail(res, `${label}: ${res.status}`));
  const lines = await readSSE(res);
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
    if (!res.ok) throw new Error(`Services: ${res.status}`);
    return res.json();
  },

  // scripts/backup.sh via a helper container (the same run as the Backups page).
  // Resolves { message, lines, run }: `run` is the run just made as GET /api/backup/history
  // describes it (status, skipped, failed), or null if that could not be read. The stream's
  // last line says "Backup complete" even when sources were skipped, so callers use `run`.
  async triggerBackup() {
    const res = await fetch('/api/operations/backup', { method: 'POST' });
    const result = await streamedResult(res, 'Backup', (last) => last.startsWith('✓'));
    let run = null;
    try {
      const hist = await fetch('/api/backup/history?n=1');
      if (hist.ok) run = (await hist.json()).backups?.[0] ?? null;
    } catch {
      // the backup itself succeeded; the caller says the details could not be read
    }
    return { ...result, run };
  },

  // `service` is a compose service or container name; the container name is
  // unambiguous (two compose services are both called "postgres").
  async restartService(service) {
    const res = await fetch('/api/operations/restart-service', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ service }),
    });
    if (!res.ok) throw new Error(await errorDetail(res, `Restart: ${res.status}`));
    return res.json();
  },

  // Pull the latest images and recreate the running non-GPU services whose image
  // changed (POST /api/stack/update). POST /api/operations/system-update is 501:
  // OS and driver updates are not run from the API.
  async triggerImageUpdate() {
    const res = await fetch('/api/stack/update', { method: 'POST' });
    return streamedResult(res, 'Update', (last) => last === 'Update complete');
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
    if (!res.ok) throw new Error(await errorDetail(res, `Logs: ${res.status}`));
    return res.json();
  },
};
