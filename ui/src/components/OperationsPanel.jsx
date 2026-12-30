/**
 * Operations Panel - System Health, Diagnostics & Maintenance
 */

import { useState, useEffect, useCallback, useRef } from 'react';
import { flushSync } from 'react-dom';
import { operationsAPI } from '../utils/operationsAPI';
import { settle, reasonOf } from '../utils/settle';
import { useApp } from '../context/useApp';
import { useBackupRun } from '../hooks/useBackupRun';
import { useDialogs } from '../hooks/useDialogs';
import { useImageUpdate } from '../hooks/useImageUpdate';
import { useInFlight } from '../hooks/useInFlight';
import { useLiveRegionReady } from '../hooks/useLiveRegionReady';
import { lateNote, usePageActions } from '../hooks/usePageActions';
import { isPageActionRunning, pageActionProgress, runPageAction } from '../utils/serviceActions';
import { asSentence, busyText, errorNotice, isBusyRefusal, namingService, noAnswer } from '../utils/apiErrors';
import { IMAGE_UPDATE_CONFIRM } from '../utils/settingsAPI';
import { BackupRunOutput } from './BackupRunOutput';
import { ManualUpdates } from './ManualUpdates';
import { BusyButton } from './BusyButton';
import { Unavailable } from './Unavailable';
import { useDeliveredFailure } from '../hooks/useDeliveredFailure';
import { PageHeader } from './PageHeader';
import { LiveStatus } from './LiveStatus';
import { NoAnswerYet } from './NoAnswerYet';
import { TabList, TabPanel } from './TabList';
import './OperationsPanel.css';

const LOG_ROWS = 50; // log lines the Logs tab asks for and lists (operationsAPI.getLogs limit)

// The one-shot containers, as scripts/lib/boot-services.sh knows them by name.
const ONE_SHOT = /-init(-permissions)?$/;

// Why Restart is off for a service of GET /api/operations/services, or null. The
// refusals of POST /api/operations/restart-service, in its order. `known` is the
// service's row in GET /api/services, which says what the other list does not.
function restartOffReason(svc, known) {
  if (svc.container === 'loadout-manager') return 'loadout-manager cannot restart itself.';
  if (known?.disabled_reason) return `Opted out: ${asSentence(known.disabled_reason)}`;
  // Whatever its state: a restart would start it outside the loadout's checks.
  if (svc.gpu) return 'GPU services are run by loadouts: activate one that includes it. If the active one does, stop it and activate it again.';
  if (svc.status === 'not_deployed') return 'Not deployed: there is no container to restart.';
  if (svc.status === 'running' || svc.status === 'restarting') return null;
  if (known?.log_only_reason) return `It is not started from here: ${asSentence(known.log_only_reason)}`;
  // Accepted by the API, which then reports a failure: it does not stay running.
  if (ONE_SHOT.test(svc.name)) return 'A one-time setup step: it runs when its stack is started, then stops.';
  return null;
}

export function OperationsPanel() {
  const { state } = useApp(); // the app's /api/services poll
  const [tab, setTab] = useState('health');
  const [health, setHealth] = useState(null);
  const [healthReason, setHealthReason] = useState(null);
  const [services, setServices] = useState([]);
  const [unreadFiles, setUnreadFiles] = useState([]); // compose files whose services are not in the list
  const [servicesReason, setServicesReason] = useState(null);
  const [diagnostics, setDiagnostics] = useState(null);
  const [diagnosticsReason, setDiagnosticsReason] = useState(null);
  const [runbook, setRunbook] = useState([]);
  const [runbookReason, setRunbookReason] = useState(null);
  const [logs, setLogs] = useState([]);
  const [logsReason, setLogsReason] = useState(null);
  const [logService, setLogService] = useState('loadout-manager');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);
  // One banner per restart outcome: several can arrive together.
  const [restartResults, setRestartResults] = useState([]);
  const [refreshing, setRefreshing] = useState(false);
  const working = useInFlight(); // 'refresh' and 'diagnostics' can overlap
  // A section that a Refresh, a run or a selection replaced with "Unavailable".
  const failed = useDeliveredFailure(tab);
  // the status regions come with the loaded page
  const announce = useLiveRegionReady(!loading);

  // Answers that arrive after unmount are dropped; so is a log answer for a
  // service that is no longer the one selected (#287).
  const mounted = useRef(true);
  const logServiceRef = useRef(logService);
  // Log requests are numbered: an older answer never replaces a newer one. Only
  // the newest pick, or Refresh clicked on the Logs tab, may raise the logs alert.
  const logRequested = useRef(0);
  const logShown = useRef(0);
  const logAlerter = useRef(0);
  const logPicked = useRef(0);
  // What a pick said while a Refresh was still running: {refresh, reason}.
  const logSaid = useRef(null);
  const tabRef = useRef(tab);
  useEffect(() => { tabRef.current = tab; }, [tab]);
  const takeLogAnswer = useCallback((request, service) => {
    if (logServiceRef.current !== service || request < logShown.current) return false;
    logShown.current = request;
    return true;
  }, []);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  // Load (or reload, with the Refresh button) every section. Each section loads
  // on its own: one endpoint failing leaves the others showing.
  const loadAll = useCallback(async (alertsLogs = false) => {
    const service = logServiceRef.current;
    const request = ++logRequested.current;
    if (alertsLogs) logAlerter.current = request;
    const [he, sv, di, rb, lg] = await Promise.all([
      settle(operationsAPI.getHealth()),
      settle(operationsAPI.getServices()),
      settle(operationsAPI.runDiagnostics()),
      settle(operationsAPI.getRunbook()),
      settle(operationsAPI.getLogs(service === 'loadout-manager' ? undefined : service)),
    ]);
    if (!mounted.current) return;

    setHealth(he.value ?? null);
    setHealthReason(he.reason ?? null);
    setServices(sv.value?.services || []);
    setUnreadFiles(sv.value?.unreadable_compose_files || []);
    setServicesReason(reasonOf(sv));
    setDiagnostics(di.value ?? null);
    setDiagnosticsReason(di.reason ?? null);
    setRunbook(rb.value?.runbook || []);
    setRunbookReason(rb.reason ?? null);
    if (takeLogAnswer(request, service)) {
      setLogs(lg.value?.logs || []);
      setLogsReason(reasonOf(lg));
    }
    setLoading(false);
    return { request, logsReason: reasonOf(lg) };
  }, [takeLogAnswer]);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  const handleRefresh = async () => {
    setRefreshing(true);
    try {
      const loaded = await loadAll(tab === 'logs');
      if (!mounted.current) return;
      // Another service picked meanwhile: the reason shown is not this Refresh's,
      // and that pick delivers its own.
      const overtaken = tab === 'logs' && logAlerter.current !== loaded.request;
      // A pick pending at the click has already said this: not twice.
      const said = logSaid.current?.refresh === loaded.request
        && logSaid.current.reason === loaded.logsReason;
      if (!overtaken && !said) failed.deliver(tab);
    } finally {
      if (mounted.current) setRefreshing(false);
    }
  };

  // "Run diagnostics" runs them again, then shows the result.
  const handleRunDiagnostics = ({ currentTarget }) => working.run('diagnostics', async () => {
    // The switch removes the button: its focus goes to the tab now shown.
    const focused = document.activeElement === currentTarget;
    flushSync(() => setTab('diagnostics'));
    if (focused) document.getElementById('ops-tab-diagnostics').focus();
    const di = await settle(operationsAPI.runDiagnostics());
    if (!mounted.current) return;
    setDiagnostics(di.value ?? null);
    setDiagnosticsReason(di.reason ?? null);
    failed.deliver('diagnostics');
  });

  const { confirm } = useDialogs();

  // The same run, confirmation, log and result as the Backups and Storage pages.
  const backup = useBackupRun();

  const failureText = ({ failed: message, line, missing, unknown }) => {
    if (unknown) return message;
    if (missing) return `Update: ${message}`;
    return line ? message.replace(/^✗\s*/, '') : message;
  };
  const imageUpdate = useImageUpdate((result, outcome, late) => {
    const note = lateNote(outcome, late);
    if (result.noticed) return;
    if (result.done) setNotice({ tone: 'ok', text: `Image update complete${note}.`, items: [] });
    if (result.busy) setNotice({ tone: 'warn', text: result.busy + note, items: [] });
    if (result.failed !== undefined) setError(failureText(result) + note);
  }, { shown: !loading });

  const handleImageUpdate = async () => {
    if (imageUpdate.running) return;
    if (!(await confirm({
      title: 'Update images?',
      message: IMAGE_UPDATE_CONFIRM,
      confirmLabel: 'Update Images',
    }))) return;
    setNotice(null);
    setError(null);
    setRestartResults([]);
    // a refused request's own text starts with "Update failed: " when the API gave none
    await imageUpdate.start((result) => `Image update failed: ${failureText(result).replace(/^Update failed: /, '')}`);
  };

  // A restart is kept outside the page (utils/serviceActions.js), so it is still
  // busy, and its outcome still shown, after leaving and coming back. While the
  // page only says it is loading it takes none: leaving then would drop them.
  const restarts = usePageActions(loading ? null : 'restart', async (outcome, late) => {
    const { id, name, value: r, error: failure } = outcome;
    let tone = 'ok';
    let text;
    if (!failure) {
      // note: a database container is restarted, not recreated
      text = [`${r.service} restarted (${r.current_status}).`, r.note].filter(Boolean).join(' ');
    } else if (isBusyRefusal(failure)) {
      tone = 'warn';
      text = busyText(failure, name);
    } else {
      tone = 'fail';
      // No answer: it may have been restarted; the status read below says how it is.
      text = noAnswer(failure) ? errorNotice(`restarting ${name}`, failure) : namingService(name, failure.message);
    }
    setRestartResults((prev) => [...prev, { id, tone, text: text + lateNote(outcome, late) }]);
    // Show the status Docker reports now, whether or not the restart worked.
    try {
      const serviceData = await operationsAPI.getServices();
      if (!mounted.current) return;
      setServices(serviceData.services || []);
      setUnreadFiles(serviceData.unreadable_compose_files || []);
      setServicesReason(serviceData.available === false ? serviceData.reason : null);
      if (serviceData.available === false) failed.deliver('services');
    } catch {
      // keep the list we have
    }
  });

  const handleRestartService = async (service) => {
    const note = service === 'caddy'
      ? 'This UI is served through Caddy: the connection will drop while it restarts. '
        + 'The restart still completes; reload the page afterwards.'
      : undefined;
    if (!(await confirm({ title: `Restart ${service}?`, message: note, confirmLabel: 'Restart' }))) return;
    setNotice(null);
    setError(null);
    setRestartResults([]);
    await runPageAction('restart', service,
      (onProgress, signal) => operationsAPI.restartService(service, onProgress, signal));
  };

  const handleLogService = async (service) => {
    setLogService(service);
    logServiceRef.current = service;
    // The reason still shown is the last service's: not an alert under this name.
    failed.forget();
    const request = ++logRequested.current;
    logAlerter.current = request;
    logPicked.current = request;
    const answer = await settle(operationsAPI.getLogs(service));
    // A slower answer for a service picked earlier must not replace this one.
    if (!mounted.current || logServiceRef.current !== service) return;
    const taken = takeLogAnswer(request, service);
    if (taken) {
      setLogs(answer.value?.logs || []);
      setLogsReason(reasonOf(answer));
    }
    // Also when a Refresh from another tab has answered already: it alerts no
    // logs.
    if (logAlerter.current === request) {
      failed.deliver('logs');
    } else if (taken && logPicked.current === request && tabRef.current === 'logs') {
      // A Refresh clicked on the Logs tab is still running. Say it now: by the
      // time that one answers the user may have left, and would never be told.
      logSaid.current = { refresh: logAlerter.current, reason: reasonOf(answer) };
      failed.deliver('logs');
    }
  };

  const renderHealth = () => (
    <div className="ops-section">
      <h2>System Health</h2>
      {healthReason && <Unavailable key={failed.key('health')} role={failed.role('health')} what="system health" reason={healthReason} />}
      
      {health && (
        <div className="health-grid">
          <div className="health-card">
            <h3>Status</h3>
            <div className={`health-status ${health.status}`}>
              {{ healthy: '● Healthy', degraded: '● Degraded', unknown: '● Unknown' }[health.status] || '● Error'}
            </div>
            {health.reasons?.length > 0 && (
              <div className="health-reasons">{health.reasons.join('; ')}</div>
            )}
          </div>

          <div className="health-card">
            <h3>Uptime</h3>
            <div className="health-value">
              {health.uptime_seconds == null
                ? 'Unavailable'
                : `${Math.floor(health.uptime_seconds / 86400)}d ${Math.floor((health.uptime_seconds % 86400) / 3600)}h`}
            </div>
          </div>

          <div className="health-card">
            <h3>Storage</h3>
            {health.disk_total_gb == null ? (
              <div className="health-value">Unavailable</div>
            ) : (
              <>
                <div className="health-value">{health.disk_used_gb} GB / {health.disk_total_gb} GB</div>
                <div className="progress-bar">
                  <div className="progress-fill" style={{ width: `${health.disk_percent}%` }}></div>
                  <span className="progress-text">{health.disk_percent}%</span>
                </div>
              </>
            )}
          </div>

          <div className="health-card">
            <h3>Last Updated</h3>
            <div className="health-timestamp">{new Date(health.timestamp).toLocaleString()}</div>
          </div>
        </div>
      )}
    </div>
  );

  // Docker's own words for a container (running, exited, restarting, ...), or
  // not_deployed when compose defines the service but it was never created.
  const statusLabel = (svc) => {
    if (svc.status === 'not_deployed') return '○ Not deployed';
    if (svc.status === 'running') {
      return svc.health && svc.health !== 'healthy' ? `● Running (${svc.health})` : '● Running';
    }
    return `● ${svc.status}`;
  };

  // by container name, which both lists have
  const knownServices = new Map(Object.values(state.services).map((s) => [s.container, s]));

  const renderServices = () => (
    <div className="ops-section">
      <h2>Services Status</h2>
      {!servicesReason && unreadFiles.length > 0 && (
        <p className="ops-unread">⚠ The services of these compose files are missing here, because the files could not be
          read: {unreadFiles.join(', ')}. The loadout-manager log says why.</p>
      )}

      {servicesReason ? (
        <Unavailable key={failed.key('services')} role={failed.role('services')} what="service status" reason={servicesReason} />
      ) : services.length === 0 ? (
        unreadFiles.length === 0 && <p className="empty">No services found.</p>
      ) : (
        <div className="services-grid">
          {services.map((svc) => {
            const waitingFor = pageActionProgress(restarts, 'restart', svc.container);
            const restarting = isPageActionRunning(restarts, 'restart', svc.container);
            // none while a restart runs: the states it passes through are its own
            const offReason = restarting ? null : restartOffReason(svc, knownServices.get(svc.container));
            const reasonId = offReason ? `ops-off-${svc.container}` : undefined;
            return (
            <div key={svc.container} className="service-card">
              <div className="service-header">
                <h3>{svc.name}</h3>
                <span className={`service-status ${svc.status}`}>{statusLabel(svc)}</span>
              </div>
              <p className="service-port">{svc.port ? `:${svc.port}` : 'no published port'}</p>
              <BusyButton
                className="btn-restart"
                onClick={() => handleRestartService(svc.container)}
                busy={restarting}
                disabled={Boolean(offReason)}
                aria-describedby={reasonId}
              >
                {restarting ? 'Restarting...' : 'Restart'}
              </BusyButton>
              {offReason && <p id={reasonId} className="restart-off">{offReason}</p>}
              <LiveStatus className="restart-progress">{waitingFor}</LiveStatus>
            </div>
            );
          })}
        </div>
      )}
    </div>
  );

  const renderDiagnostics = () => (
    <div className="ops-section">
      <h2>System Diagnostics</h2>
      {diagnosticsReason && <Unavailable key={failed.key('diagnostics')} role={failed.role('diagnostics')} what="diagnostics" reason={diagnosticsReason} />}
      
      {diagnostics && (
        <>
          <div className={`diagnostics-summary ${diagnostics.overall}`}>
            <strong>Overall Status:</strong> {diagnostics.overall.toUpperCase()}
          </div>
          
          <div className="diagnostics-list">
            {diagnostics.diagnostics.map((check, idx) => (
              <div key={idx} className={`diagnostic-item ${check.status}`}>
                <div className="diagnostic-check">
                  <span className="check-icon">
                    {check.status === 'pass' ? '✓' : check.status === 'unknown' ? '?' : '✗'}
                  </span>
                  <span className="check-name">{check.check}</span>
                </div>
                <p className="check-detail">{check.detail}</p>
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  );

  const renderRunbook = () => (
    <div className="ops-section">
      <h2>Operations Runbook</h2>
      {runbookReason && <Unavailable key={failed.key('runbook')} role={failed.role('runbook')} what="runbook" reason={runbookReason} />}
      {!runbookReason && runbook.length === 0 && <p className="empty">The runbook has no sections.</p>}

      <div className="runbook-sections">
        {runbook.map((section, idx) => (
          <div key={idx} className="runbook-section">
            <h3>{section.section}</h3>
            <ol className="runbook-steps">
              {section.steps.map((step, stepIdx) => (
                <li key={stepIdx}>{step}</li>
              ))}
            </ol>
          </div>
        ))}
      </div>
    </div>
  );

  const renderMaintenance = () => (
    <div className="ops-section">
      <h2>Maintenance & Operations</h2>
      
      <div className="maintenance-grid">
        <div className="maintenance-card">
          <h3>System Backup</h3>
          <p>Back up volumes, service data, databases and configs (not model weights) to /data/backups.</p>
          <BusyButton
            className="btn-action"
            onClick={backup.start}
            busy={backup.running}
          >
            {backup.running ? 'Backing up...' : 'Start Backup'}
          </BusyButton>
          <BackupRunOutput running={backup.running} lines={backup.lines} notice={backup.notice} />
        </div>

        <div className="maintenance-card">
          <h3>Image Update</h3>
          <p>Pull the latest container images and recreate the running services that changed.
            GPU services are not touched; for those, stop the loadout and activate it again. OS
            and driver updates run on the host: <code>bash scripts/update-system.sh</code>.</p>
          <BusyButton
            className="btn-action btn-update"
            onClick={handleImageUpdate}
            busy={imageUpdate.running}
          >
            {imageUpdate.running ? 'Updating...' : 'Update Images'}
          </BusyButton>
          {imageUpdate.running && imageUpdate.log.length > 0 && (
            <p className="restart-progress">{imageUpdate.log[imageUpdate.log.length - 1]}</p>
          )}
          <NoAnswerYet waiting={imageUpdate.running && !imageUpdate.log?.length} />
        </div>

        <div className="maintenance-card">
          <h3>Diagnostics</h3>
          <p>Run full system diagnostics and health checks.</p>
          <BusyButton
            className="btn-action"
            onClick={handleRunDiagnostics}
            busy={working.isBusy('diagnostics')}
          >
            {working.isBusy('diagnostics') ? 'Running...' : 'Run Diagnostics'}
          </BusyButton>
        </div>

        <div className="maintenance-card">
          <h3>Documentation</h3>
          <p>Operations runbook and troubleshooting guide.</p>
          <button className="btn-action" onClick={() => setTab('runbook')}>
            Open Runbook
          </button>
        </div>
      </div>
    </div>
  );

  const renderLogs = () => (
    <div className="ops-section">
      <h2>Service Logs</h2>

      <label>
        Service{' '}
        <select value={logService} onChange={(e) => handleLogService(e.target.value)}>
          {[...new Set(['loadout-manager', ...services.filter((x) => x.status !== 'not_deployed')
            .map((x) => x.container)])].map((name) => (
            <option key={name} value={name}>{name}</option>
          ))}
        </select>
      </label>

      {logsReason ? (
        <Unavailable key={failed.key('logs')} role={failed.role('logs')} what={`logs of ${logService}`} reason={logsReason} />
      ) : logs.length === 0 ? (
        <p className="empty">{logService} has written no log lines.</p>
      ) : (
        <div className="logs-table">
          <div className="table-header">
            <span className="col-time">Timestamp</span>
            <span className="col-level">Level</span>
            <span className="col-message">Message</span>
          </div>
          {logs.slice(0, LOG_ROWS).map((log, idx) => (
            <div key={idx} className={`table-row ${log.level.toLowerCase()}`}>
              <span className="col-time">{log.timestamp ? new Date(log.timestamp).toLocaleString() : '—'}</span>
              <span className="col-level">{log.level}</span>
              <span className="col-message">{log.message}</span>
            </div>
          ))}
          <div className="logs-count">
            {/* The API returns at most LOG_ROWS lines (its `total` is what it returned),
                so a full page means older lines exist that are not shown. */}
            {logs.length >= LOG_ROWS
              ? `Showing the last ${LOG_ROWS} lines`
              : `${logs.length} line${logs.length === 1 ? '' : 's'}`}
          </div>
        </div>
      )}
    </div>
  );

  if (loading) {
    return (
      <div className="ops-container">
        <PageHeader title="Operations & Maintenance" hidden />
        <div className="loading">
          <div className="spinner"></div>
          <p>Loading operations data...</p>
        </div>
      </div>
    );
  }

  const noticeClass = `notice-banner${!notice || notice.tone === 'ok' ? '' : ` ${notice.tone}`}`;
  const noticeBody = notice && (
    <>
      {notice.text}
      {notice.items?.length > 0 && (
        <ul className="notice-list">
          {notice.items.map((item) => <li key={item}>{item}</li>)}
        </ul>
      )}
    </>
  );

  return (
    <div className="ops-container">
      <PageHeader title="Operations & Maintenance" className="ops-header">
        {/* aria-disabled while it loads, so the button keeps focus */}
        <button
          type="button"
          className="btn-action btn-refresh"
          onClick={() => working.run('refresh', handleRefresh)}
          aria-disabled={refreshing || undefined}
          aria-busy={refreshing || undefined}
        >
          {refreshing ? 'Refreshing...' : 'Refresh'}
        </button>
        {error && <div className="error-banner" role="alert">{error}</div>}
        {/* The status regions are always there, so that what arrives in them is
            announced; a failure is an alert of its own, outside them. */}
        <LiveStatus className={noticeClass}>{notice?.tone === 'fail' ? null : noticeBody}</LiveStatus>
        {notice?.tone === 'fail' && <div className={noticeClass} role="alert">{noticeBody}</div>}
        <ManualUpdates {...imageUpdate.manual} />
        {/* Restart outcomes: the failures first, each an alert. The region for the
            others is not atomic, so only the one just added is read. An outcome that
            is there when the page opens goes in after the region (`announce`). */}
        {restartResults.filter((r) => r.tone === 'fail').map(({ id, text }) => (
          <div key={id} className="error-banner" role="alert">{text}</div>
        ))}
        <div role="status" aria-atomic="false">
          {announce && restartResults.filter((r) => r.tone !== 'fail').map(({ id, tone, text }) => (
            <div key={id} className={`notice-banner${tone === 'ok' ? '' : ` ${tone}`}`}>{text}</div>
          ))}
        </div>
      </PageHeader>

      <TabList
        idBase="ops"
        label="Operations sections"
        className="ops-tabs"
        tabClassName="tab"
        active={tab}
        onChange={setTab}
        tabs={[
          { id: 'health', label: 'Health' },
          { id: 'services', label: `Services (${servicesReason ? '?' : `${services.filter(s => s.status === 'running').length}/${services.length}`})` },
          { id: 'diagnostics', label: 'Diagnostics' },
          { id: 'runbook', label: 'Runbook' },
          { id: 'maintenance', label: 'Maintenance' },
          { id: 'logs', label: 'Logs' },
        ]}
      />

      <TabPanel idBase="ops" id={tab} className="ops-content">
        {tab === 'health' && renderHealth()}
        {tab === 'services' && renderServices()}
        {tab === 'diagnostics' && renderDiagnostics()}
        {tab === 'runbook' && renderRunbook()}
        {tab === 'maintenance' && renderMaintenance()}
        {tab === 'logs' && renderLogs()}
      </TabPanel>
    </div>
  );
}
