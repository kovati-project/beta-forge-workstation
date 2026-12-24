/**
 * Step 7: Handoff / Completion
 *
 * Marks setup complete and shows what is really running (GET /status). It says
 * "ready" only once the backend accepted the completion; a failure shows the
 * error with Retry. The profile chosen in Step 2 is offered to start here.
 */

import { useCallback, useEffect, useState } from 'react';
import { setupAPI, clearWizardState } from '../../utils/setupAPI';
import { withBase } from '../../utils/basePath';
import { getServiceUrl } from '../../utils/serviceRegistry';

export default function Step7Handoff({ profile }) {
  const [phase, setPhase] = useState('completing'); // completing | failed | done
  const [error, setError] = useState(null);
  const [status, setStatus] = useState(null);
  const [statusError, setStatusError] = useState(null);
  const [starting, setStarting] = useState(false);
  const [startError, setStartError] = useState(null);
  const [attempt, setAttempt] = useState(0);

  const readStatus = useCallback(async () => {
    try {
      setStatus(await setupAPI.getLoadoutStatus());
      setStatusError(null);
    } catch (err) {
      setStatusError(err.message);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    const complete = async () => {
      setPhase('completing');
      setError(null);
      try {
        await setupAPI.markComplete();
      } catch (err) {
        console.error('Failed to mark setup complete:', err);
        if (!cancelled) {
          setError(err.message);
          setPhase('failed');
        }
        return;
      }
      // Done: forget the step and what the steps stored for resuming.
      clearWizardState();
      if (cancelled) return;
      setPhase('done');
      await readStatus();
    };

    complete();
    return () => { cancelled = true; };
  }, [attempt, readStatus]);

  const startProfile = async () => {
    setStarting(true);
    setStartError(null);
    try {
      await setupAPI.activateProfile(profile);
      await readStatus();
    } catch (err) {
      setStartError(err.message);
    } finally {
      setStarting(false);
    }
  };

  if (phase === 'completing') {
    return (
      <div className="setup-step handoff">
        <h2>Step 7: Finishing setup</h2>
        <p>Marking setup complete…</p>
      </div>
    );
  }

  if (phase === 'failed') {
    return (
      <div className="setup-step handoff">
        <h2>Step 7: Finishing setup</h2>
        <div className="step-error" role="alert">Could not mark setup complete: {error}</div>
        <div className="step-actions">
          <button className="btn-primary" onClick={() => setAttempt((n) => n + 1)}>Retry</button>
        </div>
      </div>
    );
  }

  const active = status?.active_profile || null;
  const running = status?.running_services || [];
  const canStart = profile && profile !== 'idle' && profile !== active;
  const links = [
    { label: '💬 Chat UI (Open WebUI)', url: getServiceUrl('open-webui') },
    { label: '📊 Monitoring (Grafana)', url: getServiceUrl('grafana') },
  ].filter((l) => l.url);

  return (
    <div className="setup-step handoff">
      <div className="completion-banner">
        <h1>✓ Setup is complete.</h1>
      </div>

      <div className="handoff-content">
        <div className="handoff-section">
          <h3>Profile</h3>
          <p>Chosen: {profile || 'none'}</p>
          {statusError ? (
            <p className="detail" role="alert">Could not read the stack status: {statusError}</p>
          ) : status ? (
            <p className="detail">
              Active now: {active || 'none'}
              {status.switching ? ' (switching…)' : ''}
              {' · '}{running.length} service{running.length === 1 ? '' : 's'} running
              {status.last_error ? ` · last error: ${status.last_error}` : ''}
            </p>
          ) : (
            <p className="detail">Reading the stack status…</p>
          )}
          {canStart && (
            <button className="btn-secondary" onClick={startProfile} disabled={starting || status?.switching}>
              {starting ? 'Starting…' : `Start ${profile}`}
            </button>
          )}
          {startError && <div className="step-error" role="alert">Could not start {profile}: {startError}</div>}
        </div>

        <div className="handoff-section">
          <h3>Access Your Services</h3>
          <div className="service-links">
            {links.map((l) => (
              <a key={l.label} href={l.url} target="_blank" rel="noreferrer">{l.label}</a>
            ))}
            <a href={withBase('/#/dashboard')}>⚙️ Control (Dashboard)</a>
          </div>
        </div>

        <div className="step-actions">
          <button
            className="btn-primary btn-large"
            onClick={() => {
              window.location.href = withBase('/#/dashboard');
            }}
          >
            Go to Dashboard →
          </button>
        </div>
      </div>
    </div>
  );
}
