import { useApp } from '../context/useApp';
import { usePoll } from './usePoll';

export const ALERTS_POLL_MS = 30000;

// Polls /api/alerts every 30 s — the app's only alert poll (Shell mounts it
// once). Feeds both the count (the /monitor sidebar badge) and the alerts
// themselves into app state; the Monitor page reads those instead of polling.
// When the poll fails the count is cleared (alerts.available is false) rather
// than left showing the last answer as if it were current (#287).
export function useAlerts() {
  const { setAlertCount, setAlerts } = useApp();

  usePoll(async ({ active, signal }) => {
    try {
      const response = await fetch('/api/alerts', { signal });
      if (!active()) return;
      if (response.ok) {
        const data = await response.json();
        if (!active()) return;
        const active_ = Array.isArray(data) ? data : [];
        setAlertCount(active_.length);
        setAlerts({ active: active_, available: true });
      } else {
        setAlertCount(0);
        setAlerts({ active: [], available: false });
      }
    } catch (error) {
      if (!active()) return;
      console.error('Failed to fetch alerts:', error);
      setAlertCount(0);
      setAlerts({ active: [], available: false });
    }
  }, ALERTS_POLL_MS);
}
