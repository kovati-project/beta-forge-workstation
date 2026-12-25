import { useCallback, useRef, useState } from 'react';

// Double-submit guard (#286). `run(key, fn)` runs fn unless a run with the same key
// is still in flight, in which case it returns undefined without calling fn.
// `isBusy(key)` (or `isBusy()` for "anything") drives the disabled state.
//
// The ref is the guard, the state only re-renders: two clicks in one tick both see
// the old state, but the second one sees the ref.
export function useInFlight() {
  const keys = useRef(new Set());
  const [busy, setBusy] = useState(() => new Set());

  const run = useCallback(async (key, fn) => {
    if (keys.current.has(key)) return undefined;
    keys.current.add(key);
    setBusy(new Set(keys.current));
    try {
      return await fn();
    } finally {
      keys.current.delete(key);
      setBusy(new Set(keys.current));
    }
  }, []);

  const isBusy = useCallback((key) => (key === undefined ? busy.size > 0 : busy.has(key)), [busy]);

  return { run, isBusy };
}
