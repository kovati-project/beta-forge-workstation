import { useState } from 'react';
import { usePoll } from './usePoll';

export function useActivity() {
  const [activity, setActivity] = useState(null);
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

  return { activity, error };
}
