import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { PageHeader } from '../components/PageHeader';
import { EnvWriteBanner } from '../components/EnvWriteBanner';
import { StateNotSavedBanner } from '../components/StateNotSavedBanner';
import { Btn } from '../components/Btn';
import SetupWizard from '../components/setup/SetupWizard';
import { setupAPI } from '../utils/setupAPI';
import { useGpuStatus } from '../hooks/useGpuStatus';
import './Setup.css';

// /setup sits outside the shell (no top bar), so it renders its own page <h1>
// through PageHeader, in every state. The wizard's steps use <h2> and below (#288).
const SETUP_TITLE = 'First-boot setup';

export function Setup() {
  const navigate = useNavigate();
  // The wizard writes docker/.env, pulls and activates: /status is polled here
  // too (the Shell's poll does not run), for the unfinished-write banner.
  useGpuStatus();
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

  let content;
  if (error) {
    content = (
      <div className="setup-status setup-status-column">
        <p role="alert">Could not read the setup status: {error}</p>
        {/* Retry goes while it asks again: after another failure the new one takes the focus. */}
        <Btn autoFocus={attempt > 0} onClick={() => { setError(null); setAttempt((n) => n + 1); }}>Retry</Btn>
      </div>
    );
  } else if (isComplete === null) {
    content = (
      <div className="setup-status" role="status">
        <div className="spinner"></div>
        {/* The spinner alone says nothing to a screen reader, nor when motion is reduced. */}
        <span className="visually-hidden">Checking setup status...</span>
      </div>
    );
  } else if (isComplete) {
    content = (
      <div className="setup-status">
        <p>Setup already complete. Redirecting to dashboard...</p>
      </div>
    );
  } else {
    content = <SetupWizard opening={attempt > 0} />;
  }

  return (
    <>
      <PageHeader title={SETUP_TITLE} hidden />
      <EnvWriteBanner />
      <StateNotSavedBanner />
      {content}
    </>
  );
}
