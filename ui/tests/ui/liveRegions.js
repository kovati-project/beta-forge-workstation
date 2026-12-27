// Counts the live regions still waiting for their text (hooks/useLiveRegionReady.js),
// so that settle() (helpers.jsx) waits for them only while there are some.
// setup.js wraps the hook with this for every test file.
import { useEffect } from 'react';

let pending = 0;

export const pendingLiveRegions = () => pending;

export function countPending(useReady) {
  return function useLiveRegionReady(shown = true) {
    const ready = useReady(shown);
    useEffect(() => {
      if (!shown || ready) return undefined;
      pending += 1;
      return () => { pending -= 1; };
    }, [shown, ready]);
    return ready;
  };
}
