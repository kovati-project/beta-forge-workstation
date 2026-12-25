import { useEffect, useRef, useSyncExternalStore } from 'react';
import { pageActionsSnapshot, subscribeServiceProgress, takeOutcomes } from '../utils/serviceActions';

// The running page actions, for isPageActionRunning() and pageActionProgress().
// `onOutcome(outcome, late)` gets each finished one of `scope` once: at once while
// the page is shown, else (`late`) when it is shown again.
export function usePageActions(scope, onOutcome) {
  const snapshot = useSyncExternalStore(subscribeServiceProgress, pageActionsSnapshot);
  const handler = useRef(onOutcome);
  useEffect(() => { handler.current = onOutcome; });
  // what is there when the page is mounted finished while it was not shown
  const mounting = useRef(true);
  useEffect(() => {
    const late = mounting.current;
    mounting.current = false;
    takeOutcomes(scope).forEach((o) => handler.current(o, late));
  }, [scope, snapshot]);
  return snapshot;
}

// Several outcomes can be shown together, so each says which service it is about.
export const namingService = (name, message) => (message.includes(name) ? message : `${name}: ${message}`);

export const lateNote = ({ finishedAt }, late) => (late
  ? ` (finished at ${finishedAt.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })})` : '');
