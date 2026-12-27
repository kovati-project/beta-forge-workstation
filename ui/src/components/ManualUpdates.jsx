import { MANUAL_PREFIX } from '../utils/settingsAPI';

// Databases an image update pulled a new image for but never recreates (#233):
// `lines` are its "Manual update needed" lines, each with what to run on the host.
export function ManualUpdates({ lines }) {
  if (lines.length === 0) return null;
  return (
    <div className="warning-banner" role="alert">
      <strong>Databases not recreated, manual update needed</strong>
      <ul>
        {lines.map((line) => <li key={line}>{line.slice(MANUAL_PREFIX.length)}</li>)}
      </ul>
    </div>
  );
}
