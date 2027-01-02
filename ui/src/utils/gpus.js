// Which GPUs the host has comes from the API, never from an assumed number. The
// indices are NVML's; nothing here counts on them being 0..n-1.

// The indices in a GET /api/metrics/gpu answer (one GPU<index> key per GPU).
// When that says `available: false` the keys are empty slots, not GPUs.
export function metricsGpuIndices(answer) {
  return Object.keys(answer || {}).flatMap((key) => {
    const match = /^GPU(\d+)$/.exec(key);
    return match ? [Number(match[1])] : [];
  });
}

// The indices of both lists, each once, in ascending order.
export function mergeGpuIndices(known = [], reported = []) {
  return [...new Set([...known, ...reported])].filter(Number.isInteger).sort((a, b) => a - b);
}

// { [index]: reason } of the GPUs that could not be read while others were, from
// /status `gpu_telemetry`.
export function unreadableGpus(telemetry) {
  return Object.fromEntries((telemetry?.unreadable || []).map((gpu) => [gpu.index, gpu.error]));
}

// The NVLink bridges the host really has, in label order: two of its GPUs that
// carry the same label. The labels come from the profiles file, so one may name a
// bridge whose other GPU the host does not have: that is no bridge. `known` are
// the GPU indices, `labels` each one's nvlink_bridge.
export function nvlinkBridges(known, labels) {
  return [...new Set(known.map((i) => labels[i]).filter(Boolean))].sort()
    .map((bridge) => ({ bridge, gpus: known.filter((i) => labels[i] === bridge) }))
    .filter((row) => row.gpus.length === 2);
}

export const bridgedGpus = (known, labels) => nvlinkBridges(known, labels).flatMap((row) => row.gpus);

// How many GPUs the host had when last seen, so that a reload draws that many
// placeholders. `storage` is window.localStorage; it can be missing or throw
// (private mode, quota).
export const GPU_COUNT_STORAGE_KEY = 'kovati.gpu.count';

export function loadGpuCount(storage) {
  try {
    const count = Number(storage?.getItem(GPU_COUNT_STORAGE_KEY));
    return Number.isInteger(count) && count > 0 && count <= 64 ? count : null;
  } catch {
    return null;
  }
}

export function saveGpuCount(storage, count) {
  try {
    if (count > 0) storage?.setItem(GPU_COUNT_STORAGE_KEY, String(count));
  } catch { /* the count just is not remembered */ }
}
