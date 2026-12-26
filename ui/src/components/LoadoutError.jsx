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
  return <div className="loadout-error" role="alert">⚠ {state.lastError}</div>;
}
