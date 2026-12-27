import { useEffect, useRef, useCallback } from 'react';
import { startPoll } from '../utils/poll';

// Run `tick({ active, signal })` now and then every `intervalMs` while mounted (see
// utils/poll.js: one request at a time, paused while the tab is hidden, late
// answers droppable with `active()`, `signal` for fetch so that a request with no
// answer after `timeoutMs` fails). The latest `tick` and `intervalMs` are used
// without restarting the loop; `timeoutMs` is read once, at mount. Returns `refresh()`, which polls now and
// resolves once that poll has ended (at once if the poller is gone).
export function usePoll(tick, intervalMs, { timeoutMs } = {}) {
  const timeoutRef = useRef(timeoutMs);
  const tickRef = useRef(tick);
  const intervalRef = useRef(intervalMs);
  const pollerRef = useRef(null);

  useEffect(() => {
    tickRef.current = tick;
    intervalRef.current = intervalMs;
  });

  useEffect(() => {
    const wait = () => (typeof intervalRef.current === 'function' ? intervalRef.current() : intervalRef.current);
    const poller = startPoll((ctx) => tickRef.current(ctx), wait, { timeoutMs: timeoutRef.current });
    pollerRef.current = poller;
    return () => {
      poller.stop();
      pollerRef.current = null;
    };
  }, []);

  return useCallback(() => pollerRef.current?.poke() ?? Promise.resolve(), []);
}
