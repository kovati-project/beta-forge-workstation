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
