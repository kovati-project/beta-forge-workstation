import { useApp } from '../context/useApp';
import { usePoll } from './usePoll';
import { NO_FOLLOW, failureText, isSignedOut } from '../utils/apiErrors';

const UNREACHABLE = 'API unreachable';

// The last answer is kept in the app state, not here: coming back to the
// Dashboard shows the feed at once, at its full height, so that Back can also
// return to a place near the bottom of the page (RouteFocus). With it, whether the
// latest read failed: an old feed must not come back looking current. `error` is
// then the text to show: "API unreachable", the signed-out text, or "API error:
// <the server's reason>" (utils/apiErrors.js failureText).
export function useActivity() {
  const { state, setActivity, activityFailed } = useApp();

  // Every 30 s, one request at a time, paused while the tab is hidden.
  usePoll(async ({ active, signal }) => {
    try {
      const response = await fetch('/api/activity', { ...NO_FOLLOW, signal });
      if (!active()) return;
      if (response.ok && !isSignedOut(response)) {
        const data = await response.json();
        if (!active()) return;
        setActivity(data);
      } else {
        const reason = await failureText(response, UNREACHABLE, 'API error: ');
        if (active()) activityFailed(reason);
      }
    } catch (error) {
      if (active()) activityFailed(await failureText(error, UNREACHABLE));
    }
  }, 30000);

  return { activity: state.activity, error: state.activityFailed };
}
