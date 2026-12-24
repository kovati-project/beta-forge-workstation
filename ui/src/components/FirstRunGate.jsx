// First-run gate: a new install has not run the setup wizard, and the Dashboard
// it would land on is a page full of errors (no secrets, no stack). On the first
// page of a session the gate asks the backend whether setup is complete and
// sends the user to /setup when it is not.
//
// It checks once per session only (utils/setupAPI.js: GATE_KEY). Later
// navigation, leaving the wizard with "Skip for now", and a re-run started from
// Settings are never redirected, so the wizard can always be left.
//
// The pages render meanwhile (one request must not delay every page load), and
// a failed check lets the user through: a backend that cannot answer is what
// the Dashboard is there to show.
import { useEffect, useState } from 'react';
import { Navigate } from 'react-router-dom';
import { setupAPI, isGateDone, markGateDone } from '../utils/setupAPI';

export function FirstRunGate({ children }) {
  const [incomplete, setIncomplete] = useState(false);

  useEffect(() => {
    if (isGateDone()) return undefined;
    let cancelled = false;
    // Marked done when the answer arrives, not before the request: StrictMode runs this
    // effect twice, and the second run must still be the one that redirects.
    setupAPI.getStatus()
      .then((status) => {
        markGateDone();
        if (!cancelled && status && status.complete === false) setIncomplete(true);
      })
      .catch(() => { markGateDone(); /* cannot tell: do not block the app */ });
    return () => { cancelled = true; };
  }, []);

  if (incomplete) return <Navigate to="/setup" replace />;
  return children;
}
