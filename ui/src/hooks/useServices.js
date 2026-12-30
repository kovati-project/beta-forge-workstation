import { useEffect } from 'react';
import { useApp } from '../context/useApp';
import { NO_FOLLOW, failureLine, isSignedOut, readFailure } from '../utils/apiErrors';
import { SLOW_POLL_TIMEOUT_MS } from '../utils/poll';
import { usePoll } from './usePoll';

export const SERVICES_POLL_MS = 10000;
const UNREACHABLE = 'Could not reach /api/services';

// Polls /api/services every 10 s (Shell mounts it once) — one request at a
// time, paused while the tab is hidden. A failed poll keeps the last list and
// records why (no answer, signed out, or the server's reason: utils/apiErrors.js);
// it is simply retried on the next one. Pages read the list from
// the app state and ask for a fresh one with `refreshServices()` from useApp().
export function useServices() {
  const { setServices, setServicesError, registerServicesRefresh } = useApp();

  const refresh = usePoll(async ({ active, signal }) => {
    try {
      const response = await fetch('/api/services', { ...NO_FOLLOW, signal });
      if (!active()) return;
      if (response.ok && !isSignedOut(response)) {
        const data = await response.json();
        if (active()) setServices({ services: data });
      } else {
        const failure = await readFailure(response);
        const detail = failure.kind === 'answered'
          ? failure.reason || `GET /api/services answered HTTP ${response.status}`
          : failureLine(failure, UNREACHABLE);
        if (active()) setServicesError(detail);
      }
    } catch (error) {
      if (!active()) return;
      console.error('Failed to fetch services:', error);
      // no answer: the poll's time limit says so ("no answer within 30 seconds")
      const unanswered = error?.name === 'TimeoutError' ? error.message : UNREACHABLE;
      const detail = failureLine(await readFailure(error), unanswered);
      if (active()) setServicesError(detail);
    }
  }, SERVICES_POLL_MS, { timeoutMs: SLOW_POLL_TIMEOUT_MS }); // one Docker inspect per service

  useEffect(() => registerServicesRefresh(refresh), [registerServicesRefresh, refresh]);
}
