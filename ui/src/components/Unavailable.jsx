import './Unavailable.css';

/**
 * The state shown when the API answers {"available": false, "reason": "..."}
 * (or a request fails): say why there is no data, never show blanks or defaults.
 *
 * Not a live region by itself: it mostly stands where the data would be. Where
 * it appears next to data already shown, put it in a LiveStatus; a failed action
 * takes role="alert".
 */
export function Unavailable({ reason, what, role }) {
  return (
    <div className="unavailable" role={role}>
      <strong>Unavailable{what ? `: ${what}` : ''}</strong>
      <span className="unavailable-reason">{reason || 'no reason given'}</span>
    </div>
  );
}
