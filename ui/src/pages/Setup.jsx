import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import SetupWizard from '../components/setup/SetupWizard';
import { setupAPI } from '../utils/setupAPI';
import './Setup.css';

export function Setup() {
  const navigate = useNavigate();
  const [isComplete, setIsComplete] = useState(null);
  const [error, setError] = useState(null);
  // Retry asks again in place; it used to reload the whole app (#288).
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let cancelled = false;
    let redirect = null;
    const checkStatus = async () => {
      try {
        const status = await setupAPI.getStatus();
        if (cancelled) return;
        setIsComplete(status.complete);

        // Already complete: go to the dashboard through the router, not a full
        // page load.
        if (status.complete) {
          redirect = setTimeout(() => navigate('/dashboard', { replace: true }), 1000);
        }
      } catch (err) {
        console.error('Failed to check setup status:', err);
        if (!cancelled) setError(err.message);
      }
    };

    checkStatus();
    // Leaving the page (or unmounting) cancels the redirect: it must not pull the
    // user off whatever page they went to in the meantime.
    return () => {
      cancelled = true;
      if (redirect) clearTimeout(redirect);
    };
  }, [navigate, attempt]);

  if (error) {
    return (
      <div className="setup-status setup-status-column">
        <p role="alert">Could not read the setup status: {error}</p>
        <button onClick={() => { setError(null); setAttempt((n) => n + 1); }}>Retry</button>
      </div>
    );
  }

  if (isComplete === null) {
    return (
      <div className="setup-status">
        <div className="spinner"></div>
      </div>
    );
  }

  if (isComplete) {
    return (
      <div className="setup-status">
        <p>Setup already complete. Redirecting to dashboard...</p>
      </div>
    );
  }

  return <SetupWizard />;
}
