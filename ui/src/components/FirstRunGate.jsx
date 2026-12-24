// First-run gate: a new install has not run the setup wizard, and the Dashboard
// it would land on is a page full of errors (no secrets, no stack). Ask the
// backend once whether setup is complete and send the user to /setup when it
// is not.
//
// The pages render meanwhile (one request must not delay every page load), and
// a failed check lets the user through: a backend that cannot answer is what
// the Dashboard is there to show.
import { useEffect, useState } from 'react';
import { Navigate } from 'react-router-dom';
import { setupAPI } from '../utils/setupAPI';

export function FirstRunGate({ children }) {
  const [incomplete, setIncomplete] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setupAPI.getStatus()
      .then((status) => { if (!cancelled && status && status.complete === false) setIncomplete(true); })
      .catch(() => { /* cannot tell: do not block the app */ });
    return () => { cancelled = true; };
  }, []);

  if (incomplete) return <Navigate to="/setup" replace />;
  return children;
}
