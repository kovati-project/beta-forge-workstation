import { useApp } from '../context/useApp';
import { usePoll } from './usePoll';

// The last answer is kept in the app state, not here: coming back to the
// Dashboard shows the feed at once, at its full height, so that Back can also
// return to a place near the bottom of the page (RouteFocus). With it, whether the
// latest read failed: an old feed must not come back looking current.
export function useActivity() {
  const { state, setActivity, activityFailed } = useApp();

  // Every 30 s, one request at a time, paused while the tab is hidden.
  usePoll(async ({ active, signal }) => {
    try {
      const response = await fetch('/api/activity', { signal });
      if (!active()) return;
      if (response.ok) {
        const data = await response.json();
        if (!active()) return;
        setActivity(data);
      } else {
        activityFailed();
      }
    } catch {
      if (active()) activityFailed();
    }
  }, 30000);

  return { activity: state.activity, error: state.activityFailed };
}
