import { useEffect } from 'react';
import { useApp } from '../context/AppContext';
import { errorDetail } from '../utils/apiErrors';
import { usePoll } from './usePoll';

export const SERVICES_POLL_MS = 10000;

// Polls /api/services every 10 s (Shell mounts it once) — one request at a
// time, paused while the tab is hidden. A failed poll keeps the last list and
// records why; it is simply retried on the next one. Pages read the list from
// the app state and ask for a fresh one with `refreshServices()` from useApp().
export function useServices() {
  const { setServices, setServicesError, registerServicesRefresh } = useApp();

  const refresh = usePoll(async ({ active }) => {
    try {
      const response = await fetch('/api/services');
      if (!active()) return;
      if (response.ok) {
        const data = await response.json();
        if (active()) setServices({ services: data });
      } else {
        const detail = await errorDetail(response, `GET /api/services answered HTTP ${response.status}`);
        if (active()) setServicesError(detail);
      }
    } catch (error) {
      if (!active()) return;
      console.error('Failed to fetch services:', error);
      setServicesError(error.message || 'GET /api/services failed');
    }
  }, SERVICES_POLL_MS);

  useEffect(() => registerServicesRefresh(refresh), [registerServicesRefresh, refresh]);
}
