import { useEffect, useState } from 'react';

// Long enough for the empty region to be painted and taken up by a screen reader.
export const LIVE_REGION_DELAY_MS = 100;

// False until a moment after the live region is on the page (`shown`). What can be
// there already when the page or tab is opened (an outcome that arrived meanwhile)
// is put in the region only then, so that it is a change, and is announced.
export function useLiveRegionReady(shown = true) {
  const [ready, setReady] = useState(false);
  useEffect(() => {
    if (!shown) return undefined;
    const timer = setTimeout(() => setReady(true), LIVE_REGION_DELAY_MS);
    return () => clearTimeout(timer);
  }, [shown]);
  return ready;
}
