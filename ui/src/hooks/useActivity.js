import { useState } from 'react';
import { useApp } from '../context/useApp';
import { usePoll } from './usePoll';

// The last answer is kept in the app state, not here: coming back to the
// Dashboard shows the feed at once, at its full height, so that Back can also
// return to a place near the bottom of the page (RouteFocus).
export function useActivity() {
  const { state, setActivity } = useApp();
  const [error, setError] = useState(null);

  // Every 30 s, one request at a time, paused while the tab is hidden.
  usePoll(async ({ active, signal }) => {
    try {
      const response = await fetch('/api/activity', { signal });
      if (!active()) return;
      if (response.ok) {
        const data = await response.json();
        if (!active()) return;
        setActivity(data);
        setError(null);
      } else {
        setError('API unreachable');
      }
    } catch {
      if (active()) setError('API unreachable');
    }
  }, 30000);

  return { activity: state.activity, error };
}
