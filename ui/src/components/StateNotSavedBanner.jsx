import { useApp } from '../context/useApp';
import { LiveStatus } from './LiveStatus';
import './StateNotSavedBanner.css';

// Shown while loadout-manager cannot save which loadout is running (/status
// state_not_saved, the reason): the switch itself worked, so nothing else says so.
// Or while it could not read what it had saved (state_not_read): "no loadout is
// active" may then be wrong.
export function StateNotSavedBanner() {
  const { state } = useApp();
  // One child: LiveStatus counts an array as something to show.
  let notice = null;
  if (state.stateNotSaved) {
    notice = (
      <>
        <strong>The active loadout could not be saved.</strong>
        <p>After a restart, the loadout saved before comes back, not the current one.</p>
        <p>{state.stateNotSaved}. Saving is tried again about every 30 seconds, and this notice goes away once it works.</p>
      </>
    );
  } else if (state.stateNotRead) {
    notice = (
      <>
        <strong>The saved loadout state could not be read.</strong>
        <p>The active loadout may be missing or wrong here. Check what is running before you start another one.</p>
        <p>{state.stateNotRead}. This notice goes away once a loadout is started or stopped; a copy of the old file is kept.</p>
      </>
    );
  }
  return <LiveStatus className="warning-banner state-not-saved-banner">{notice}</LiveStatus>;
}
