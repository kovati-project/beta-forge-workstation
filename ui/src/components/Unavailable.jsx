import './Unavailable.css';

/**
 * The state shown when the API answers {"available": false, "reason": "..."}
 * (or a request fails): say why there is no data, never show blanks or defaults.
 */
export function Unavailable({ reason, what }) {
  return (
    <div className="unavailable" role="status">
      <strong>Unavailable{what ? `: ${what}` : ''}</strong>
      <span className="unavailable-reason">{reason || 'no reason given'}</span>
    </div>
  );
}
