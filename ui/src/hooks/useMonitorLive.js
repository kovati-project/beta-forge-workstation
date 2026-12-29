import { useState, useSyncExternalStore } from 'react';
import { getContainerMetrics, getGPUMetrics } from '../utils/monitorAPI';
import { systemMetricsPoll } from './useSystemMetrics';
import { SLOW_POLL_TIMEOUT_MS } from '../utils/poll';
import { usePoll } from './usePoll';

const GPU_POLL_MS = 5000;
const HOST_POLL_MS = 15000;

// Live values for the Monitor overview (NVML via /api/metrics/gpu, psutil via
// /api/metrics/system, cAdvisor via /api/metrics/containers). These do not depend
// on Prometheus, so they keep working when the history graphs are unavailable.
// Each value is null until its first answer. A failed read of the GPUs or the host
// is {failed: <text to show>} (utils/apiErrors.js failureText), which the panels
// show as "unavailable"; the containers' is {available: false, reason}. /api/metrics/system comes
// from the poll the sidebar already runs (useSystemMetrics), not a third one (#287).
// Every poll here is one request at a time and pauses while the tab is hidden.
export function useMonitorLive() {
  const [gpu, setGpu] = useState(null);
  const [containers, setContainers] = useState(null);
  const sys = useSyncExternalStore(systemMetricsPoll.subscribe, systemMetricsPoll.getSnapshot);
  const system = sys.error ? { failed: sys.error } : sys.data;

  usePoll(async ({ active, signal }) => {
    const data = await getGPUMetrics({ signal });
    if (active()) setGpu(data);
  }, GPU_POLL_MS);

  usePoll(async ({ active, signal }) => {
    const data = await getContainerMetrics({ signal });
    if (active()) setContainers(data);
  }, HOST_POLL_MS, { timeoutMs: SLOW_POLL_TIMEOUT_MS }); // Prometheus, then Docker

  return { gpu, system, containers };
}
