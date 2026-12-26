import { useEffect, useState } from 'react';
import { useApp } from '../context/useApp';
import './LoadoutError.css';

// Why the last switch or stop failed (/status last_error), on the Dashboard and the
// Loadout page. The backend keeps it until the next switch or stop begins.
export function LoadoutError() {
  const { state } = useApp();
  // Not during a switch or stop, when it is the previous one's (and /status can still
  // carry it just after a switch was accepted), nor when /status fails and no active
  // loadout is known: then only that failure is told.
  if (!state.lastError || state.switching || (!state.activeProfile && state.statusError)) return null;
  // A new element for each failure and each wording of it: see Failure.
  return <Failure key={`${state.lastErrorAt} ${state.lastError}`} />;
}

// An alert only for a failure that is news: one not there when the app was opened
// and not announced yet, whether it arrives on this page or did while another was
// shown. Decided when the element is made: it keeps the role while it stays, and
// one made later for the same failure has none. A backend without last_error_at
// gets no alert.
function Failure() {
  const { state, dispatch } = useApp();
  const at = state.lastErrorAt;   // the same for as long as the element is: it is in the key
  const [news] = useState(() => at !== null && at !== state.shownErrorAt);
  useEffect(() => {
    if (news) dispatch({ type: 'ERROR_SHOWN', payload: at });
  }, [news, at, dispatch]);
  return <div className="loadout-error" role={news ? 'alert' : undefined}>⚠ {state.lastError}</div>;
}
