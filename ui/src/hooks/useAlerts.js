import { useApp } from '../context/useApp';
import { usePoll } from './usePoll';
import { NO_FOLLOW, failureText, isSignedOut } from '../utils/apiErrors';

export const ALERTS_POLL_MS = 30000;
const UNREACHABLE = 'Could not reach /api/alerts';

// Polls /api/alerts every 30 s — the app's only alert poll (Shell mounts it
// once). Feeds both the count (the /monitor sidebar badge) and the alerts
// themselves into app state; the Monitor page reads those instead of polling.
// When the poll fails the count is cleared (alerts.available is false) rather
// than left showing the last answer as if it were current (#287), and `reason`
// says why (utils/apiErrors.js failureText).
export function useAlerts() {
  const { setAlertCount, setAlerts } = useApp();

  usePoll(async ({ active, signal }) => {
    try {
      const response = await fetch('/api/alerts', { ...NO_FOLLOW, signal });
      if (!active()) return;
      if (response.ok && !isSignedOut(response)) {
        const data = await response.json();
        if (!active()) return;
        const active_ = Array.isArray(data) ? data : [];
        setAlertCount(active_.length);
        setAlerts({ active: active_, available: true });
      } else {
        const reason = await failureText(response, UNREACHABLE);
        if (!active()) return;
        setAlertCount(0);
        setAlerts({ active: [], available: false, reason });
      }
    } catch (error) {
      if (!active()) return;
      console.error('Failed to fetch alerts:', error);
      const reason = await failureText(error, UNREACHABLE);
      if (!active()) return;
      setAlertCount(0);
      setAlerts({ active: [], available: false, reason });
    }
  }, ALERTS_POLL_MS);
}
