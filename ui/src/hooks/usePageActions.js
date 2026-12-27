import { useEffect, useRef, useSyncExternalStore } from 'react';
import { pageActionsSnapshot, subscribeServiceProgress, takeOutcomes } from '../utils/serviceActions';

// The running page actions, for isPageActionRunning() and pageActionProgress().
// `onOutcome(outcome, late)` gets each finished one of `scope` once: at once while
// the page is shown, else (`late`) when it is shown again. A null `scope` takes
// none: the page cannot show them yet.
export function usePageActions(scope, onOutcome) {
  const snapshot = useSyncExternalStore(subscribeServiceProgress, pageActionsSnapshot);
  const handler = useRef(onOutcome);
  useEffect(() => { handler.current = onOutcome; });
  // what is there when the page can first show it finished while it was not shown
  const mounting = useRef(true);
  useEffect(() => {
    if (!scope) return;
    const late = mounting.current;
    mounting.current = false;
    takeOutcomes(scope).forEach((o) => handler.current(o, late));
  }, [scope, snapshot]);
  return snapshot;
}

// With the date when that was not today: an image update's result stays on the server.
export const lateNote = ({ finishedAt }, late) => {
  if (!late) return '';
  const day = finishedAt.toDateString() === new Date().toDateString() ? {} : { day: 'numeric', month: 'short' };
  return ` (finished at ${finishedAt.toLocaleString([], { ...day, hour: '2-digit', minute: '2-digit' })})`;
};
