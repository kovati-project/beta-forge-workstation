import { useEffect, useRef } from 'react';
import { useApp } from '../context/AppContext';

// Polls /api/alerts every 30 s — the app's only alert poll (Shell mounts it
// once). Feeds both the count (the /monitor sidebar badge) and the alerts
// themselves into app state; the Monitor page reads those instead of polling.
export function useAlerts() {
  const { setAlertCount, setAlerts } = useApp();
  const intervalRef = useRef(null);

  useEffect(() => {
    const pollAlerts = async () => {
      try {
        const response = await fetch('/api/alerts');
        if (response.ok) {
          const data = await response.json();
          const active = Array.isArray(data) ? data : [];
          setAlertCount(active.length);
          setAlerts({ active, available: true });
        } else {
          setAlerts({ active: [], available: false });
        }
      } catch (error) {
        console.error('Failed to fetch alerts:', error);
        setAlerts({ active: [], available: false });
      }
    };

    // Initial poll
    pollAlerts();

    // Set up polling: 30s interval
    intervalRef.current = setInterval(pollAlerts, 30000);

    return () => {
      if (intervalRef.current) {
        clearInterval(intervalRef.current);
      }
    };
  }, [setAlertCount, setAlerts]);
}
