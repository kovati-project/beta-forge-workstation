import { useSyncExternalStore } from 'react';
import { createSharedPoll } from '../utils/poll';

export const SYSTEM_METRICS_POLL_MS = 10000;

// /api/metrics/system is shown by the sidebar (uptime), the dashboard and the
// Monitor overview. They share one poll (every 10 s while any of them is
// mounted, paused while the tab is hidden) instead of three (#287).
export const systemMetricsPoll = createSharedPoll(async ({ signal }) => {
  const response = await fetch('/api/metrics/system', { signal });
  if (!response.ok) throw new Error('API unreachable');
  return response.json();
}, SYSTEM_METRICS_POLL_MS);

// { metrics, error }: metrics is the last good answer (null until the first);
// error is set while the latest poll failed.
export function useSystemMetrics() {
  const snap = useSyncExternalStore(systemMetricsPoll.subscribe, systemMetricsPoll.getSnapshot);
  return { metrics: snap.data, error: snap.error ? 'API unreachable' : null };
}
