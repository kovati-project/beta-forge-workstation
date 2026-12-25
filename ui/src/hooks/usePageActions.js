import { useEffect, useRef, useSyncExternalStore } from 'react';
import { pageActionsSnapshot, subscribeServiceProgress, takeOutcomes } from '../utils/serviceActions';

// The running page actions, for isPageActionRunning() and pageActionProgress().
// `onOutcome` gets each finished one of `scope` once: at once while the page is
// shown, else when it is shown again.
export function usePageActions(scope, onOutcome) {
  const snapshot = useSyncExternalStore(subscribeServiceProgress, pageActionsSnapshot);
  const handler = useRef(onOutcome);
  useEffect(() => { handler.current = onOutcome; });
  useEffect(() => { takeOutcomes(scope).forEach((o) => handler.current(o)); }, [scope, snapshot]);
  return snapshot;
}
