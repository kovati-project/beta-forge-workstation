import { LiveStatus } from './LiveStatus';
import './StaleList.css';

// Above a list that could not be read again after a save that got no answer: the
// old rows stay, and may not show what the save did.
export function StaleList({ what, reason }) {
  return (
    <LiveStatus className="warning-banner stale-list">
      {reason && `⚠ Could not reload the ${what} (${reason}). This is the last list received, so it may be out of date.`}
    </LiveStatus>
  );
}
