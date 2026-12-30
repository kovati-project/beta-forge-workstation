/**
 * Step 7: Handoff / Completion
 *
 * Marks setup complete and shows what is really running (GET /status). It says
 * "ready" only once the backend accepted the completion; a failure shows the
 * error with Retry. The profile chosen in Step 2 is offered to start here.
 */

import { useEffect, useRef, useState } from 'react';
import { useDialogs } from '../../hooks/useDialogs';
import { useStepFocus } from '../../hooks/useStepFocus';
import { usePoll } from '../../hooks/usePoll';
import { STATUS_POLL_MS, STATUS_POLL_SWITCHING_MS } from '../../hooks/useGpuStatus';
import { setupAPI, clearWizardState } from '../../utils/setupAPI';
import { withBase } from '../../utils/basePath';
import { busyText, errorNotice, noAnswer, noticeKind } from '../../utils/apiErrors';
import { getServiceUrl } from '../../utils/serviceRegistry';
import { LiveStatus } from '../LiveStatus';
import { BusyButton } from '../BusyButton';
import { NoAnswerYet } from '../NoAnswerYet';

// The wizard is outside the Shell, so the handoff has its own /status poll (#399);
// the one in pages/Setup.jsx only feeds the docker/.env banner.
function LoadoutHandoff({ profile }) {
  const [status, setStatus] = useState(null);
  const [statusError, setStatusError] = useState(null);
  const [starting, setStarting] = useState(false);
  const [sending, setSending] = useState(false);   // the /activate request, without an answer yet
  const [startError, setStartError] = useState(null);
  const startingRef = useRef(false);   // two clicks in one tick both see old state
  const heading = useRef(null);
  const pressed = useRef(false);       // Start was, on this visit
  const { confirm, notifyIfGone } = useDialogs();

  const refresh = usePoll(async ({ active, signal }) => {
    try {
      const data = await setupAPI.getLoadoutStatus({ signal });
      if (!active()) return;
      setStatus(data);
      setStatusError(null);
    } catch (err) {
      if (active()) setStatusError(err.message);
    }
  }, status?.switching ? STATUS_POLL_SWITCHING_MS : STATUS_POLL_MS);

  const startProfile = async () => {
    if (startingRef.current) return;
    startingRef.current = true;
    pressed.current = true;
    setStarting(true);
    setStartError(null);
    try {
      // What is active now, not when this page last asked.
      const now = await setupAPI.getLoadoutStatus().catch(() => null);
      if (now?.active_profile !== profile) {
        // A switch stops the running loadout's services first (#270).
        // On a new host the model slots may still be empty: ask then too.
        const warnings = await setupAPI.getModelWarnings(profile);
        const stops = now
          ? now.active_profile && `This stops the services of the active loadout "${now.active_profile}" first.`
          : 'The stack status could not be read. A switch stops the services of the active loadout first.';
        if ((stops || warnings.length > 0) && !(await confirm({
          title: `Switch to "${profile}"?`,
          message: [...warnings.map((w) => `⚠ ${w}.`), stops].filter(Boolean).join('\n\n'),
          confirmLabel: warnings.length > 0 ? 'Switch anyway' : 'Switch',
        }))) return;
        setSending(true);
        await setupAPI.activateProfile(profile);
        setSending(false);
      }
      await refresh();
    } catch (err) {
      const busy = busyText(err);
      // No answer: the switch may have started; the status read below says so.
      setStartError({ message: errorNotice(`starting ${profile}`, err, `Could not start ${profile}`), busy });
      notifyIfGone(busy ? `"${profile}" was not started. ${busy}` : errorNotice(`starting "${profile}"`, err),
        { kind: busy ? 'warning' : noticeKind(err) });
      if (noAnswer(err)) refresh();
      // Refused for something else that is running: read the status now, to say so.
      if (busy) refresh();
    } finally {
      startingRef.current = false;
      setStarting(false);
      setSending(false);
    }
  };

  const active = status?.active_profile || null;
  const running = status?.running_services || [];
  const skipped = status?.skipped_services || [];
  const canStart = profile && profile !== 'idle' && profile !== active;
  const switching = Boolean(status?.switching); // also while the stack is being stopped
  // Not while /status can't be read: `switching` is then the last known value.
  const whyNot = canStart && switching && !statusError
    ? 'Start is unavailable while a loadout is being switched or stopped.' : null;

  // A "Busy:" refusal from before or during a switch is old news once it has
  // ended: left there, it would say something is still running.
  useEffect(() => {
    if (!switching) return undefined;
    return () => setStartError((e) => (e?.busy ? null : e));
  }, [switching]);

  // Once the chosen loadout is active its Start button goes: if the focus went
  // with it, the section's heading takes it.
  useEffect(() => {
    if (!canStart && pressed.current && document.activeElement === document.body) heading.current.focus();
  }, [canStart]);

  return (
    <div className="handoff-section">
      <h3 ref={heading} tabIndex={-1}>Loadout</h3>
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
      {!statusError && skipped.map((s) => <p className="detail" key={s.service}>{s.reason}</p>)}
      {canStart && (
        <BusyButton className="btn-secondary" onClick={startProfile} busy={starting || switching}
          aria-describedby={whyNot ? 'handoff-start-reason' : undefined}>
          {starting ? 'Starting…' : `Start ${profile}`}
        </BusyButton>
      )}
      <NoAnswerYet waiting={sending} />
      <div id="handoff-start-reason">
        <LiveStatus className="step-busy">{whyNot || (canStart ? startError?.busy : null)}</LiveStatus>
      </div>
      {startError && !startError.busy && (
        <div className="step-error" role="alert">{startError.message}</div>
      )}
    </div>
  );
}

export default function Step7Handoff({ profile }) {
  const [phase, setPhase] = useState('completing'); // completing | failed | done
  const [error, setError] = useState(null);
  const [attempt, setAttempt] = useState(0);
  // Retry goes with the error it was under: the heading takes the focus.
  const stepRef = useStepFocus(attempt);

  useEffect(() => {
    let cancelled = false;
    const complete = async () => {
      setPhase('completing');
      setError(null);
      try {
        await setupAPI.markComplete();
      } catch (err) {
        console.error('Failed to mark setup complete:', err);
        // No answer: it may have been marked. The setup status says; when it
        // cannot be read either, the step says it is not known.
        const done = noAnswer(err) && await setupAPI.getStatus().then((s) => s.complete === true, () => false);
        if (!done) {
          if (!cancelled) {
            setError(noAnswer(err) ? errorNotice('marking setup complete', err)
              : `Could not mark setup complete: ${err.message}`);
            setPhase('failed');
          }
          return;
        }
      }
      // Done: forget the step and what the steps stored for resuming.
      clearWizardState();
      if (cancelled) return;
      setPhase('done');
    };

    complete();
    return () => { cancelled = true; };
  }, [attempt]);

  // The <div> around the heading is there as in the finished step, so that it
  // stays the same element and keeps the focus Next gave it.
  if (phase === 'completing') {
    return (
      <div className="setup-step handoff" ref={stepRef}>
        <div><h2 tabIndex={-1}>Step 7: Finishing setup</h2></div>
        <p>Marking setup complete…</p>
      </div>
    );
  }

  if (phase === 'failed') {
    return (
      <div className="setup-step handoff" ref={stepRef}>
        <div><h2 tabIndex={-1}>Step 7: Finishing setup</h2></div>
        <div className="step-error" role="alert">{error}</div>
        <div className="step-actions">
          <button className="btn-primary" onClick={() => setAttempt((n) => n + 1)}>Retry</button>
        </div>
      </div>
    );
  }

  const links = [
    { label: '💬 Chat UI (Open WebUI)', url: getServiceUrl('open-webui') },
    { label: '📊 Monitoring (Grafana)', url: getServiceUrl('grafana') },
  ].filter((l) => l.url);

  return (
    <div className="setup-step handoff" ref={stepRef}>
      <div className="completion-banner">
        <h2 tabIndex={-1}>✓ Setup is complete.</h2>
      </div>

      <div className="handoff-content">
        <LoadoutHandoff profile={profile} />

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
