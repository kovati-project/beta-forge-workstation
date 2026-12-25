// Resources API utilities
import { errorDetail } from './apiErrors.js';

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
    const response = await fetch('/api/models/vllm/local');
    if (response.ok) return await response.json();
    throw new Error(await errorDetail(response, `HTTP ${response.status}`));
  } catch (error) {
    console.error('Failed to fetch vLLM local models:', error);
    throw error;
  }
}

export async function activateVllmModel(slot, model) {
  const response = await fetch('/api/models/vllm/activate', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ slot, model }),
  });
  if (!response.ok) {
    throw new Error(await errorDetail(response, 'Failed to activate model'));
  }
  return response.json();
}

export async function searchHuggingFace(query, task = '', limit = 20) {
  const params = new URLSearchParams({ limit: String(limit) });
  if (query) params.set('q', query);
  if (task) params.set('task', task);
  const response = await fetch(`/api/models/hf/search?${params}`);
  if (!response.ok) {
    throw new Error(await errorDetail(response, 'Hugging Face search failed'));
  }
  return response.json();
}

export async function getLocalModels() {
  const response = await fetch('/api/models/local');
  if (!response.ok) {
    throw new Error(await errorDetail(response, 'Failed to scan local models'));
  }
  return response.json();
}

export async function registerLocalModel(path, name) {
  const response = await fetch('/api/models/local/register', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ path, name }),
  });
  if (!response.ok) {
    throw new Error(await errorDetail(response, 'Failed to register model'));
  }
  return response.json();
}

// An Error with the API's message, plus `status` and the raw `detail` (a string,
// or an object such as {message, code, slots}) for callers that act on a refusal.
async function apiError(response, fallback) {
  let detail = null;
  try {
    detail = (await response.clone().json())?.detail ?? null;
  } catch {
    // body was not JSON
  }
  const err = new Error(await errorDetail(response, fallback));
  err.status = response.status;
  err.detail = detail;
  return err;
}

// `overwrite` replaces a complete model already saved under `localName` (#398);
// without it the backend answers 409 (detail.code 'model_exists', detail.slots).
export async function downloadVllmModel(repoId, localName, { overwrite = false } = {}) {
  const body = { repo_id: repoId, local_name: localName };
  if (overwrite) body.overwrite = true;
  const response = await fetch('/api/models/vllm/download', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    throw await apiError(response, 'Failed to start download');
  }
  return response.json();
}

// Removes a partial download's directory (#398). Refused (409) for a complete
// model, one a slot serves, and the download in progress.
export async function deleteIncompleteDownload(name) {
  const response = await fetch(
    `/api/models/vllm/download/incomplete/${encodeURIComponent(name)}`, { method: 'DELETE' });
  if (!response.ok) {
    throw await apiError(response, 'Failed to delete the incomplete download');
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
export async function getVllmDownloadStatus() {
  try {
    const response = await fetch('/api/models/vllm/download/status');
    if (response.ok) return await response.json();
    return null;
  } catch (error) {
    console.error('Failed to fetch download status:', error);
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
export async function getVectorCollections() {
  try {
    const response = await fetch('/api/vectors/collections');
    if (response.ok) return await response.json();
    throw new Error(await errorDetail(response, `HTTP ${response.status}`));
  } catch (error) {
    console.error('Failed to fetch vector collections:', error);
    throw error;
  }
}

export async function deleteVectorCollection(name) {
  try {
    const response = await fetch(`/api/vectors/collections/${encodeURIComponent(name)}`, { method: 'DELETE' });
    if (response.ok) return await response.json();
    throw new Error(await errorDetail(response, `Failed to delete collection (HTTP ${response.status})`));
  } catch (error) {
    console.error('Failed to delete collection:', error);
    throw error;
  }
}

export async function reEmbedCollection(name) {
  try {
    const response = await fetch('/api/vectors/re-embed', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ collection: name }),
    });
    if (response.ok) return await response.json();
    throw new Error(await errorDetail(response, `Failed to re-embed collection (HTTP ${response.status})`));
  } catch (error) {
    console.error('Failed to re-embed collection:', error);
    throw error;
  }
}

export async function getStorageSummary() {
  try {
    const response = await fetch('/api/storage/summary');
    if (response.ok) return await response.json();
    throw new Error(await errorDetail(response, `HTTP ${response.status}`));
  } catch (error) {
    console.error('Failed to fetch storage summary:', error);
    throw error;
  }
}

export async function getStorageDetail(type, name) {
  try {
    const response = await fetch(
      `/api/storage/detail?type=${encodeURIComponent(type)}&name=${encodeURIComponent(name)}`
    );
    if (response.ok) return await response.json();
    return null;
  } catch (error) {
    console.error('Failed to fetch storage detail:', error);
    return null;
  }
}

export async function getBackupHistory() {
  try {
    const response = await fetch('/api/backup/history');
    if (response.ok) return await response.json();
    throw new Error(await errorDetail(response, `HTTP ${response.status}`));
  } catch (error) {
    console.error('Failed to fetch backup history:', error);
    throw error;
  }
}
