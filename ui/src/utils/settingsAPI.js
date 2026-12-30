// Settings API utilities
import { apiError, errorDetail } from './apiErrors';
import { fetchWithProgress } from './progress.js';
import { DOCKER_READ_TIMEOUT_MS, withReadLimit } from './readLimit.js';
import { withSaveLimit } from './saveLimit.js';

export async function getSecrets() {
  return withReadLimit(async (signal) => {
    const response = await fetch('/api/secrets', { signal });
    if (!response.ok) throw new Error(await errorDetail(response, `HTTP ${response.status}`));
    return response.json();
  });
}

export async function rotateSecret(key) {
  try {
    const response = await fetch(`/api/secrets/${key}/rotate`, {
      method: 'POST',
    });
    if (response.ok) return await response.json();
    throw await apiError(response, `HTTP ${response.status}`);
  } catch (error) {
    console.error('Failed to rotate secret:', error);
    throw error;
  }
}

export async function rotateAllSecrets() {
  try {
    const response = await fetch('/api/secrets/rotate-all', {
      method: 'POST',
    });
    if (response.ok) return await response.json();
    throw await apiError(response, `HTTP ${response.status}`);
  } catch (error) {
    console.error('Failed to rotate all secrets:', error);
    throw error;
  }
}

// Resolves to the network config, or {unavailable: reason} when it cannot be
// read: the caller shows the reason instead of blank or default values.
export async function getNetwork({ signal } = {}) {
  try {
    const response = await fetch('/api/network', { signal });
    if (response.ok) return await response.json();
    return { unavailable: await errorDetail(response, `HTTP ${response.status}`) };
  } catch (error) {
    if (error?.name !== 'AbortError') console.error('Failed to fetch network config:', error);
    return { unavailable: error.message };
  }
}

// {running, port, reason (only when not running)}, or {unavailable: reason} when it cannot be
// read (not "stopped").
export async function getAuthStatus() {
  try {
    return await withReadLimit(async (signal) => {
      const response = await fetch('/api/auth/status', { signal });
      if (response.ok) return response.json();
      return { unavailable: await errorDetail(response, `HTTP ${response.status}`) };
    });
  } catch (error) {
    console.error('Failed to fetch auth status:', error);
    return { unavailable: error.message };
  }
}

// {images: [...]}, or {images: [], error} when they could not be read.
export async function getStackImages() {
  try {
    return await withReadLimit(async (signal) => {
      const response = await fetch('/api/stack/images', { signal });
      if (response.ok) return response.json();
      return { images: [], error: await errorDetail(response, `HTTP ${response.status}`) };
    }, DOCKER_READ_TIMEOUT_MS);
  } catch (error) {
    console.error('Failed to fetch stack images:', error);
    return { images: [], error: error.message };
  }
}

// Settings > Stack and Operations > Image Update run the same POST /api/stack/update;
// both ask the same question (#288).
export const IMAGE_UPDATE_CONFIRM = 'Pull the latest images and recreate running services whose image changed? '
  + 'GPU services are not touched.';

// Start of an update stream line about a database to recreate by hand
// (MANUAL_PREFIX in loadout-manager/api/stack.py).
export const MANUAL_PREFIX = 'Manual update needed: ';

// POST /api/stack/update runs as a job on the server: it goes on when the page
// goes away, and getUpdateJob() and followUpdate() show it again. Which run a
// stream is of is in this header: the job's `started`.
export const UPDATE_JOB_HEADER = 'X-Job-Started';

// The image update the server has ({status, started, finished, log, ...}), null
// when it has none (nothing run since loadout-manager started), undefined when it
// cannot be asked.
export async function getUpdateJob() {
  try {
    return await withReadLimit(async (signal) => {
      const response = await fetch('/api/stack/update/job?n=5000', { signal });
      if (!response.ok) return undefined;
      return (await response.json()).job ?? null;
    });
  } catch {
    return undefined;
  }
}

// The stream of that run, from its first line.
export async function followUpdate() {
  const response = await fetch('/api/stack/update/job/stream');
  if (response.ok) return response;
  throw await apiError(response, `HTTP ${response.status}`);
}

export async function updateAllServices() {
  try {
    const response = await fetch('/api/stack/update', {
      method: 'POST',
    });
    if (response.ok) return response; // Return response for streaming
    throw await apiError(response, `Update failed: HTTP ${response.status}`);
  } catch (error) {
    console.error('Failed to update services:', error);
    throw error;
  }
}

// `onProgress` gets a line while the rollback waits for a database.
export async function rollbackService(serviceName, onProgress, signal) {
  try {
    const response = await fetchWithProgress(`/api/stack/rollback/${encodeURIComponent(serviceName)}`, {
      method: 'POST',
      signal,
    }, onProgress);
    if (response.ok) return await response.json();
    throw await apiError(response, `Rollback failed: HTTP ${response.status}`);
  } catch (error) {
    console.error('Failed to rollback service:', error);
    throw error;
  }
}

// {unavailable: reason} when the config cannot be read; no invented schedule.
export async function getBackupConfig() {
  try {
    return await withReadLimit(async (signal) => {
      const response = await fetch('/api/backup/config', { signal });
      if (response.ok) return response.json();
      return { unavailable: await errorDetail(response, `HTTP ${response.status}`) };
    });
  } catch (error) {
    console.error('Failed to fetch backup config:', error);
    return { unavailable: error.message };
  }
}

// Rejects when the history cannot be read: the page says so instead of "No backups yet".
export async function getBackupHistory(n) {
  try {
    return await withReadLimit(async (signal) => {
      const response = await fetch(`/api/backup/history?n=${n}`, { signal });
      if (response.ok) return response.json();
      throw new Error(await errorDetail(response, `HTTP ${response.status}`));
    });
  } catch (error) {
    console.error('Failed to fetch backup history:', error);
    throw error;
  }
}

export async function deleteBackup(backupId) {
  try {
    const response = await fetch(`/api/backup/${encodeURIComponent(backupId)}`, {
      method: 'DELETE',
    });
    if (response.ok) return await response.json();
    throw await apiError(response, `Failed to delete backup (HTTP ${response.status})`);
  } catch (error) {
    console.error('Failed to delete backup:', error);
    throw error;
  }
}

// GET /api/setup/status answers {complete, source, flag_path}. Resolves to
// {completed, source, flag_path}, or {unavailable: reason} when it cannot be read:
// the caller shows the reason instead of a made-up "pending".
export async function getPlatformSetup() {
  try {
    return await withReadLimit(async (signal) => {
      const response = await fetch('/api/setup/status', { signal });
      if (response.ok) {
        const body = await response.json();
        return { completed: Boolean(body.complete), source: body.source, flag_path: body.flag_path };
      }
      return { unavailable: await errorDetail(response, `HTTP ${response.status}`) };
    });
  } catch (error) {
    console.error('Failed to fetch platform setup:', error);
    return { unavailable: error.message };
  }
}

// {config: [...]}, or {config: [], error} when the settings could not be read.
export async function getConfig() {
  try {
    return await withReadLimit(async (signal) => {
      const response = await fetch('/api/config', { signal });
      if (response.ok) return response.json();
      return { config: [], error: await errorDetail(response, `HTTP ${response.status}`) };
    });
  } catch (error) {
    console.error('Failed to fetch config:', error);
    return { config: [], error: error.message };
  }
}

// `affects`: the services the server recreates after writing the value (the
// entry's `affects`). With none it only writes docker/.env, and the save has a
// time limit (utils/saveLimit.js). A recreate is awaited by the server and can
// take minutes (180 s for each service, api/secrets.py): no limit then, nor
// when `affects` is not given.
export async function updateConfig(key, value, { affects } = {}) {
  const send = async (signal) => {
    const response = await fetch(`/api/config/${encodeURIComponent(key)}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ value }),
      signal,
    });
    if (response.ok) return response.json();
    throw await apiError(response, `Failed to update config (HTTP ${response.status})`);
  };
  try {
    return await (Array.isArray(affects) && affects.length === 0 ? withSaveLimit(send) : send());
  } catch (error) {
    console.error('Failed to update config:', error);
    throw error;
  }
}
