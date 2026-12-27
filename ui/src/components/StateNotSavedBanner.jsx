import { useApp } from '../context/useApp';
import { LiveStatus } from './LiveStatus';
import './StateNotSavedBanner.css';

// Shown while loadout-manager cannot save which loadout is running (/status
// state_not_saved, the reason): the switch itself worked, so nothing else says so.
export function StateNotSavedBanner() {
  const { state } = useApp();
  const reason = state.stateNotSaved;
  return (
    <LiveStatus className="warning-banner state-not-saved-banner">
      {reason && (
        <>
          <strong>Which loadout is running could not be saved.</strong>
          <p>After a restart, the loadout saved before comes back, not the current one.</p>
          <p>{reason}. Saving is tried again about every 30 seconds, and this notice goes away once it works.</p>
        </>
      )}
    </LiveStatus>
  );
}
