import { useCallback, useState } from 'react';

// Which failure was just delivered by something the user did (a Refresh, a
// selection, a button): the `Unavailable` that shows it takes role="alert"; one
// that is there when the page or tab is opened is page content and has no role.
// Call deliver(where) when the answer is in, whether it failed or not, and give
// the `Unavailable` for `where` both key(where) and role(where): a new key makes
// it a new element, so a second identical failure is announced again. forget()
// when the failure is over or left behind. A panel with tabs passes the one shown
// as `place`: changing it (a click, or Back and Forward) forgets too, so that
// coming back does not repeat an announcement.
export function useDeliveredFailure(place) {
  const [delivered, setDelivered] = useState(null); // { where, n }
  const [shown, setShown] = useState(place);
  if (shown !== place) {
    setShown(place);
    setDelivered(null);
  }
  const deliver = useCallback((where) => setDelivered((d) => ({ where, n: (d?.n || 0) + 1 })), []);
  const forget = useCallback(() => setDelivered(null), []);
  const is = (where) => delivered !== null && delivered.where === where;
  return {
    deliver,
    forget,
    key: (where) => (is(where) ? delivered.n : 0),
    role: (where) => (is(where) ? 'alert' : undefined),
  };
}
