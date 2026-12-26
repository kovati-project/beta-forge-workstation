// Training API utilities
import { errorDetail, formatDetail } from './apiErrors';

// The training API does not run jobs yet: /api/training/start, /stop and /export
// answer 501 (loadout-manager/api/training.py). Until they exist the workflows keep
// Launch disabled and show TRAINING_UNSUPPORTED_NOTICE; they never activate a
// loadout first, since that stops whatever is running for a job that cannot start.
export const TRAINING_JOBS_SUPPORTED = false;
export const TRAINING_UNSUPPORTED_NOTICE =
  'Training jobs are not supported from the UI yet. To train, stop the active loadout (Stop All on the ' +
  'Dashboard, or activate idle), then activate one on the Loadout page: training-lora-text starts an ' +
  'Axolotl run with AXOLOTL_CONFIG at once; with training-lora-image or training-unsloth, train in the ' +
  'Kohya or Unsloth Studio web UI.';

// A failed request as an Error that keeps the HTTP status, so callers can tell
// "not implemented" (501) from a real failure.
async function httpError(response, fallback) {
  const error = new Error(await errorDetail(response, fallback));
  error.status = response.status;
  return error;
}

export async function startTraining(config) {
  try {
    const response = await fetch('/api/training/start', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(config),
    });
    if (response.ok) {
      return await response.json();
    }
    throw await httpError(response, 'Failed to start training');
  } catch (error) {
    console.error('Failed to start training:', error);
    throw error;
  }
}

export async function stopTraining() {
  try {
    const response = await fetch('/api/training/stop', { method: 'POST' });
    if (response.ok) {
      return await response.json();
    }
    throw await httpError(response, 'Failed to stop training');
  } catch (error) {
    console.error('Failed to stop training:', error);
    throw error;
  }
}

export async function exportCheckpoint(runName) {
  try {
    const response = await fetch('/api/training/export', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ run_name: runName }),
    });
    if (response.ok) {
      return await response.json();
    }
    throw await httpError(response, 'Failed to export checkpoint');
  } catch (error) {
    console.error('Failed to export checkpoint:', error);
    throw error;
  }
}

// Always resolves to { files, path, error }; error is null on success.
export async function getStorageList(path) {
  try {
    const response = await fetch(`/api/storage/list?path=${encodeURIComponent(path)}`);
    if (response.ok) {
      const data = await response.json();
      return { files: data.files || [], path: data.path ?? path, error: null };
    }
    const body = await response.json().catch(() => null);
    return { files: [], path, error: formatDetail(body?.detail) || `HTTP ${response.status}` };
  } catch (error) {
    console.error('Failed to list storage:', error);
    return { files: [], path, error: error.message };
  }
}

export async function getStoragePreview(path, lines = 3) {
  try {
    const response = await fetch(
      `/api/storage/preview?path=${encodeURIComponent(path)}&n=${lines}`
    );
    if (response.ok) {
      return await response.json();
    }
    return null;
  } catch (error) {
    console.error('Failed to get preview:', error);
    return null;
  }
}
