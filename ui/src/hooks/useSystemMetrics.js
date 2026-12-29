import { useSyncExternalStore } from 'react';
import { createSharedPoll } from '../utils/poll';
import { NO_FOLLOW, failureText, isSignedOut } from '../utils/apiErrors';

export const SYSTEM_METRICS_POLL_MS = 10000;
const UNREACHABLE = 'API unreachable';

// /api/metrics/system is shown by the sidebar (uptime), the dashboard and the
// Monitor overview. They share one poll (every 10 s while any of them is
// mounted, paused while the tab is hidden) instead of three (#287).
// A failed poll's error is the text to show (utils/apiErrors.js failureText).
export const systemMetricsPoll = createSharedPoll(async ({ signal }) => {
  let response;
  try {
    response = await fetch('/api/metrics/system', { ...NO_FOLLOW, signal });
    if (response.ok && !isSignedOut(response)) return await response.json();
  } catch (error) {
    throw new Error(await failureText(error, UNREACHABLE), { cause: error });
  }
  throw new Error(await failureText(response, UNREACHABLE, 'API error: '));
}, SYSTEM_METRICS_POLL_MS);

// { metrics, error }: metrics is the last good answer (null until the first);
// error is set while the latest poll failed: "API unreachable", the signed-out
// text, or "API error: <the server's reason>".
export function useSystemMetrics() {
  const snap = useSyncExternalStore(systemMetricsPoll.subscribe, systemMetricsPoll.getSnapshot);
  return { metrics: snap.data, error: snap.error };
}
