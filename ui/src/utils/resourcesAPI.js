// Resources API utilities
import { apiError, errorDetail } from './apiErrors.js';
import { SCAN_TIMEOUT_MS, withReadLimit } from './readLimit.js';
import { withSaveLimit } from './saveLimit.js';

export async function loadLoRA(path, baseModel) {
  try {
    const response = await fetch('/api/models/load-lora', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path, base_model: baseModel }),
    });
    if (response.ok) return await response.json();
    throw new Error(await errorDetail(response, 'Failed to load LoRA'));
  } catch (error) {
    console.error('Failed to load LoRA:', error);
    throw error;
  }
}

// The read helpers below (vLLM models, bucket listings, vector collections, storage
// summary) throw when the request fails, with the API's `detail` as the message: an
// empty list is a real answer ("nothing here"), so a failure must not be returned as
// one. Callers show the message ("Unavailable: ...").
export async function getVllmLocalModels() {
  try {
    return await withReadLimit(async (signal) => {
      const response = await fetch('/api/models/vllm/local', { signal });
      if (response.ok) return response.json();
      throw new Error(await errorDetail(response, `HTTP ${response.status}`));
    }, SCAN_TIMEOUT_MS);
  } catch (error) {
    console.error('Failed to fetch vLLM local models:', error);
    throw error;
  }
}

// Load into a slot: the backend only repoints the slot's link in the model
// directory (api/models.py activate_vllm_model) and restarts nothing, so it is a
// short save (utils/saveLimit.js). The vLLM server reads the slot when it starts.
export async function activateVllmModel(slot, model) {
  return withSaveLimit(async (signal) => {
    const response = await fetch('/api/models/vllm/activate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ slot, model }),
      signal,
    });
    if (!response.ok) throw await apiError(response, 'Failed to activate model');
    return response.json();
  });
}

export async function searchHuggingFace(query, task = '', limit = 20) {
  const params = new URLSearchParams({ limit: String(limit) });
  if (query) params.set('q', query);
  if (task) params.set('task', task);
  return withReadLimit(async (signal) => {
    const response = await fetch(`/api/models/hf/search?${params}`, { signal });
    if (!response.ok) {
      throw new Error(await errorDetail(response, 'Hugging Face search failed'));
    }
    return response.json();
  });
}

export async function getLocalModels() {
  return withReadLimit(async (signal) => {
    const response = await fetch('/api/models/local', { signal });
    if (!response.ok) {
      throw new Error(await errorDetail(response, 'Failed to scan local models'));
    }
    return response.json();
  }, SCAN_TIMEOUT_MS);
}

// A link in the model directory: a short save (utils/saveLimit.js).
export async function registerLocalModel(path, name) {
  return withSaveLimit(async (signal) => {
    const response = await fetch('/api/models/local/register', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path, name }),
      signal,
    });
    if (!response.ok) throw await apiError(response, 'Failed to register model');
    return response.json();
  });
}

// `overwrite` downloads into a name that already holds a finished model; without
// it the backend answers 409 (#398).
export async function downloadVllmModel(repoId, localName, { overwrite = false } = {}) {
  const response = await fetch('/api/models/vllm/download', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ repo_id: repoId, local_name: localName, overwrite }),
  });
  if (!response.ok) {
    throw new Error(await errorDetail(response, 'Failed to start download'));
  }
  return response.json();
}

// Removes a partial download. The backend refuses (409) while a slot points at
// it, a running server serves it or it is being downloaded.
export async function deleteIncompleteDownload(name) {
  const response = await fetch(`/api/models/vllm/incomplete/${encodeURIComponent(name)}`, {
    method: 'DELETE',
  });
  if (!response.ok) {
    throw new Error(await errorDetail(response, 'Failed to delete the download'));
  }
  return response.json();
}

// Asks the running download to stop. The backend answers {status: 'cancelling'};
// the status poll then shows 'cancelled' once the partial files are gone.
export async function cancelVllmDownload() {
  const response = await fetch('/api/models/vllm/download/cancel', { method: 'POST' });
  if (!response.ok) {
    throw new Error(await errorDetail(response, 'Failed to cancel the download'));
  }
  return response.json();
}

// Resolves to the status object, or null when the request failed. Callers must
// treat null as "unknown" and keep what they last knew: {} is a real answer
// ("no download"), so returning it on a failed poll made a blip look like the
// download had vanished.
export async function getVllmDownloadStatus({ signal } = {}) {
  try {
    const response = await fetch('/api/models/vllm/download/status', { signal });
    if (response.ok) return await response.json();
    return null;
  } catch (error) {
    if (error?.name !== 'AbortError') console.error('Failed to fetch download status:', error);
    return null;
  }
}

export async function getStoragePreview(path, lines = 5) {
  try {
    const response = await fetch(
      `/api/storage/preview?path=${encodeURIComponent(path)}&n=${lines}`
    );
    if (response.ok) return await response.json();
    return null;
  } catch (error) {
    console.error('Failed to get preview:', error);
    return null;
  }
}

export async function deleteStorageFile(path) {
  try {
    const response = await fetch(`/api/storage/file?path=${encodeURIComponent(path)}`, {
      method: 'DELETE',
    });
    if (response.ok) return await response.json();
    throw new Error(await errorDetail(response, `Failed to delete file (HTTP ${response.status})`));
  } catch (error) {
    console.error('Failed to delete file:', error);
    throw error;
  }
}

// {collections: [{name, count, dimension}]}; count and dimension are null when Qdrant's
// collection info could not be read (api/vectors.py).
export async function getVectorCollections({ signal } = {}) {
  try {
    const response = await fetch('/api/vectors/collections', { signal });
    if (response.ok) return await response.json();
    throw new Error(await errorDetail(response, `HTTP ${response.status}`));
  } catch (error) {
    if (error?.name !== 'AbortError') console.error('Failed to fetch vector collections:', error);
    throw error;
  }
}

// The API gives Qdrant 30 s to connect, to take the request and to answer, each
// (api/vectors.py): 90 s at most.
const VECTOR_DELETE_TIMEOUT_MS = 120000;

export async function deleteVectorCollection(name) {
  try {
    return await withSaveLimit(async (signal) => {
      const response = await fetch(`/api/vectors/collections/${encodeURIComponent(name)}`, { method: 'DELETE', signal });
      if (response.ok) return await response.json();
      throw await apiError(response, `Failed to delete collection (HTTP ${response.status})`);
    }, VECTOR_DELETE_TIMEOUT_MS);
  } catch (error) {
    console.error('Failed to delete collection:', error);
    throw error;
  }
}

export async function getStorageSummary() {
  try {
    return await withReadLimit(async (signal) => {
      const response = await fetch('/api/storage/summary', { signal });
      if (response.ok) return response.json();
      throw new Error(await errorDetail(response, `HTTP ${response.status}`));
    }, SCAN_TIMEOUT_MS);
  } catch (error) {
    console.error('Failed to fetch storage summary:', error);
    throw error;
  }
}

export async function getStorageDetail(type, name) {
  try {
    return await withReadLimit(async (signal) => {
      const response = await fetch(`/api/storage/detail?type=${encodeURIComponent(type)}&name=${encodeURIComponent(name)}`, { signal });
      if (response.ok) return response.json();
      throw new Error(await errorDetail(response, `HTTP ${response.status}`));
    }, SCAN_TIMEOUT_MS);
  } catch (error) {
    console.error('Failed to fetch storage detail:', error);
    throw error;
  }
}

export async function getBackupHistory() {
  try {
    return await withReadLimit(async (signal) => {
      const response = await fetch('/api/backup/history', { signal });
      if (response.ok) return response.json();
      throw new Error(await errorDetail(response, `HTTP ${response.status}`));
    });
  } catch (error) {
    console.error('Failed to fetch backup history:', error);
    throw error;
  }
}
