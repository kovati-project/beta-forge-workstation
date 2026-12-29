import { flushSync } from 'react-dom';
import { MANUAL_PREFIX } from '../utils/settingsAPI';
import './ManualUpdates.css';

// Databases an image update pulled a new image for but never recreates (#233):
// `lines` are its "Manual update needed" lines, each with what to run on the host.
// `quiet`: from before the page was loaded or already named in notices, so not announced again.
export function ManualUpdates({ lines, quiet, dismiss }) {
  if (lines.length === 0) return null;
  // The button leaves with the list: the focus goes to the section it was in, on
  // Operations to the page heading.
  const onDismiss = (event) => {
    const home = event.currentTarget.closest('.stack-section')
      || document.querySelector('#main-content h1');
    flushSync(dismiss);
    home?.focus();
  };
  return (
    <div className="warning-banner" role={quiet ? undefined : 'alert'}>
      <strong>Databases not recreated, manual update needed</strong>
      <ul>
        {lines.map((line) => <li key={line}>{line.slice(MANUAL_PREFIX.length)}</li>)}
      </ul>
      {dismiss && (
        <button type="button" className="manual-dismiss" aria-label="Dismiss the manual update list" onClick={onDismiss}>
          Dismiss
        </button>
      )}
    </div>
  );
}
