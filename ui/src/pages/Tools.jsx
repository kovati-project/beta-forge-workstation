import { useState, useCallback, useMemo } from 'react';
import { useApp } from '../context/useApp';
import { useDialogs } from '../hooks/useDialogs';
import { ServiceGroup } from '../components/ServiceGroup';
import { ServicesNotice } from '../components/ServicesNotice';
import { LiveStatus } from '../components/LiveStatus';
import { displayGroups } from '../utils/serviceRegistry';
import { apiError, busyText, errorNotice, isBusyRefusal, noticeKind } from '../utils/apiErrors';
import { TOOLS_RESTART, runPageAction, withService } from '../utils/serviceActions';
import { operationsAPI } from '../utils/operationsAPI';
import { useLiveRegionReady } from '../hooks/useLiveRegionReady';
import { lateNote, usePageActions } from '../hooks/usePageActions';
import { PageHeader } from '../components/PageHeader';
import './Tools.css';

export function Tools() {
  // refreshServices() asks the app's /api/services poll for the list now
  // (after a start/stop) instead of a request of this page's own (#287). It
  // never throws: a failed poll keeps the list and records why.
  const { state, refreshServices, serviceActionStarted, serviceActionEnded } = useApp();
  const [error, setError] = useState(null);  // { text, busy }
  const { notifyIfGone } = useDialogs();
  // Restart outcomes, oldest first: { id, name, tone: 'ok' | 'warn' | 'fail', text,
  // alert }. One per service (its latest), so a restart of one service never hides
  // how another went, also when several finished while the page was not shown.
  const [restarts, setRestarts] = useState([]);
  // The status region for the outcomes is there before them (useLiveRegionReady).
  const announce = useLiveRegionReady();

  // Restarts run outside the page (utils/serviceActions.js): one still running
  // when the page is left is shown here when it comes back.
  usePageActions(TOOLS_RESTART, async (outcome, late) => {
    const { id, name, value: r, error: failure } = outcome;
    let tone = 'ok';
    let text;
    if (!failure) {
      // note: a database container is restarted, not recreated
      text = [`${name} restarted (${r.current_status}).`, r.note].filter(Boolean).join(' ');
    } else if (isBusyRefusal(failure)) {
      tone = 'warn';
      text = busyText(failure, name);
    } else {
      // no answer: it may have been restarted (the list read below says how it is)
      tone = 'fail';
      text = errorNotice(`restarting ${name}`, failure);
    }
    // A failure the user's click delivered is an alert (as useDeliveredFailure
    // decides it); one that finished while the page was not shown is page content.
    const entry = { id, name, tone, text: text + lateNote(outcome, late), alert: tone === 'fail' && !late };
    setRestarts((prev) => [...prev.filter((e) => e.name !== name), entry]);
    // Show what the server says now, whether or not the restart worked.
    await refreshServices();
  });

  // `container` is what restart-service resolves unambiguously (GET /api/services).
  // Only this service's earlier outcome is dropped; the others stay.
  const handleRestartService = useCallback(async (serviceName, container) => {
    setRestarts((prev) => prev.filter((e) => e.name !== serviceName));
    await runPageAction(TOOLS_RESTART, serviceName,
      (onProgress, signal) => operationsAPI.restartService(container, onProgress, signal));
  }, []);

  const dismissRestart = (id) => setRestarts((prev) => prev.filter((e) => e.id !== id));

  const handleToggleService = useCallback(
    (serviceName, shouldStart) => withService(serviceName, async (send) => {
      const action = shouldStart ? 'start' : 'stop';

      // Optimistic: the reducer shows 'starting' / 'stopping' for this service
      // until the action ends, whatever a poll answers meanwhile, and touches
      // no other service, so two quick toggles do not overwrite each other (#287).
      // It also keeps the card busy when it is remounted meanwhile.
      serviceActionStarted(serviceName, shouldStart ? 'starting' : 'stopping');

      try {
        const response = await send(action);

        if (!response.ok) {
          // GPU services are refused (409) outside the active loadout; the
          // API's detail says which loadout to activate.
          throw await apiError(response, `Failed to ${action} service`);
        }

        setError(null);
      } catch (err) {
        const busy = busyText(err, serviceName);
        // No answer: it may have been done; the list read below shows its state.
        const text = busy || errorNotice(`${shouldStart ? 'starting' : 'stopping'} ${serviceName}`, err);
        setError({ text, busy: Boolean(busy) });
        // A start or stop can take minutes: say it after a page change too.
        notifyIfGone(text, { kind: busy ? 'warning' : noticeKind(err) });
      } finally {
        // Back to what the server says: fetch the list, then drop the pending
        // status (either way, so a failed action is never stuck on "starting").
        await refreshServices();
        serviceActionEnded(serviceName);
      }
    }),
    [serviceActionStarted, serviceActionEnded, refreshServices, notifyIfGone]
  );

  const { groups, count: totalServices } = useMemo(() => displayGroups(state.services), [state.services]);

  return (
    <div className="tools-page">
      <PageHeader title="Tools" hidden />
      <div className="tools-header">
        <span className="tools-title">Service Catalog</span>
        {/* No count of a list that has not been read. */}
        {state.servicesLoaded && (
          <span className="tools-subtitle">
            {groups.length} groups · {totalServices} services
          </span>
        )}
      </div>

      <ServicesNotice className="tools-notice" />

      {error && !error.busy && (
        <div className="tools-error" role="alert">
          <span className="error-icon" aria-hidden="true">⚠</span>
          <span className="error-message">{error.text}</span>
          <button onClick={() => setError(null)} aria-label="Dismiss error">×</button>
        </div>
      )}
      {/* Restart failures first, each an alert when the user's click brought it. */}
      {restarts.filter((r) => r.tone === 'fail').map(({ id, name, text, alert }) => (
        <div key={id} className="tools-error" role={alert ? 'alert' : undefined}>
          <span className="error-icon" aria-hidden="true">⚠</span>
          <span className="error-message">{text}</span>
          <button onClick={() => dismissRestart(id)} aria-label={`Dismiss the ${name} restart error`}>×</button>
        </div>
      ))}
      {/* The others in one status region that is not atomic: only the one just
          added is read. */}
      <div role="status" aria-atomic="false" className="tools-restart-outcomes">
        {announce && restarts.filter((r) => r.tone !== 'fail').map(({ id, name, tone, text }) => (
          <div key={id} className={tone === 'warn' ? 'tools-busy' : 'tools-ok'}>
            {tone === 'warn' && <span className="error-icon" aria-hidden="true">⚠</span>}
            <span className="restart-message">{text}</span>
            <button onClick={() => dismissRestart(id)} aria-label={`Dismiss the ${name} restart notice`}>×</button>
          </div>
        ))}
      </div>
      <LiveStatus className="tools-busy">
        {error?.busy && (
          <>
            <span className="error-icon" aria-hidden="true">⚠</span>
            <span className="busy-message">{error.text}</span>
            <button onClick={() => setError(null)} aria-label="Dismiss notice">×</button>
          </>
        )}
      </LiveStatus>

      <div className="tools-groups">
        {groups.map((group) => (
          <ServiceGroup
            key={group.name}
            group={group}
            onToggleService={handleToggleService}
            onRestartService={handleRestartService}
          />
        ))}
      </div>
    </div>
  );
}
