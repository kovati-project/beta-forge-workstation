import { useEffect, useRef, useCallback } from 'react';
import { startPoll } from '../utils/poll';

// Run `tick({ active })` now and then every `intervalMs` while mounted (see
// utils/poll.js: one request at a time, paused while the tab is hidden, late
// answers droppable with `active()`). The latest `tick` and `intervalMs` are
// used without restarting the loop. Returns `refresh()`, which polls now and
// resolves once that poll has ended (at once if the poller is gone).
export function usePoll(tick, intervalMs) {
  const tickRef = useRef(tick);
  const intervalRef = useRef(intervalMs);
  const pollerRef = useRef(null);

  useEffect(() => {
    tickRef.current = tick;
    intervalRef.current = intervalMs;
  });

  useEffect(() => {
    const wait = () => (typeof intervalRef.current === 'function' ? intervalRef.current() : intervalRef.current);
    const poller = startPoll((ctx) => tickRef.current(ctx), wait);
    pollerRef.current = poller;
    return () => {
      poller.stop();
      pollerRef.current = null;
    };
  }, []);

  return useCallback(() => pollerRef.current?.poke() ?? Promise.resolve(), []);
}
