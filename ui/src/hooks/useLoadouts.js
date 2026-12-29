import { useEffect, useRef, useState } from 'react';
import { useApp } from '../context/useApp';
import { errorDetail } from '../utils/apiErrors';
import { usePoll } from './usePoll';

// GET /loadouts returns a dict keyed by profile name (no `profiles` wrapper).
// ProfileGrid/ProfileCard expect an array with `name` on each entry, and read
// GPU indices as numbers from `gpus` (the API sends `exclusive_gpus` as strings).
export function normalizeLoadouts(data) {
  if (!data || typeof data !== 'object' || Array.isArray(data)) {
    throw new Error('the answer is not a list of loadouts');
  }
  return Object.entries(data).map(([name, p]) => ({
    ...p,
    name,
    gpus: (p?.exclusive_gpus || []).map(Number),
  }));
}

// The profile list only changes when someone writes it (the editor and the
// assistant call `refresh` after a save) or when the active profile changes
// (each entry carries `active`), so it is fetched on those, plus a slow 60 s
// poll for edits made elsewhere — not every 3 s (#287). A failed fetch keeps the
// last list and sets `error` to why (the server's `detail.message`, or
// "HTTP <status>" without one); the next good one clears it. `unreachable` is
// true when that failure had no HTTP answer at all (a network error, a timeout).
export const LOADOUTS_POLL_MS = 60000;

export function useLoadouts() {
  const { state } = useApp();
  const [profiles, setProfiles] = useState(null);
  const [error, setError] = useState(null);
  const [unreachable, setUnreachable] = useState(false);

  const refresh = usePoll(async ({ active, signal }) => {
    let answered = false;
    try {
      const response = await fetch('/loadouts', { signal });
      if (!active()) return;
      answered = true;
      if (response.ok) {
        const data = await response.json().catch(() => null);
        if (!active()) return;
        signal.throwIfAborted(); // no body in time: not "not a list of loadouts"
        setProfiles(normalizeLoadouts(data));
        setError(null);
        setUnreachable(false);
      } else {
        const detail = await errorDetail(response, `HTTP ${response.status}`);
        if (active()) {
          setError(detail);
          setUnreachable(false);
        }
      }
    } catch (e) {
      if (active()) {
        setError(e.message || 'no answer');
        setUnreachable(!answered);
      }
    }
  }, LOADOUTS_POLL_MS);

  const lastActive = useRef(state.activeProfile);
  useEffect(() => {
    if (lastActive.current !== state.activeProfile) {
      lastActive.current = state.activeProfile;
      refresh();
    }
  }, [state.activeProfile, refresh]);

  return { profiles, error, unreachable, refresh };
}
