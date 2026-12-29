import React, { useState, useEffect, useRef, useSyncExternalStore } from 'react';
import { useSearchParams } from 'react-router-dom';
import { Btn } from './Btn';
import { BusyButton } from './BusyButton';
import { useDialogs } from '../hooks/useDialogs';
import { useServiceProgress } from '../hooks/useServiceProgress';
import { isSwitchedOn, statusColor, statusDetail, statusLabel } from '../utils/statusColor';
import { Toggle } from './Toggle';
import { LiveStatus } from './LiveStatus';
import { DotStatus } from './DotStatus';
import { Tag } from './Tag';
import { getServiceUrl, isOptedOut, ALWAYS_ON_SERVICES, BATCH_SERVICES, BATCH_HINTS } from '../utils/serviceRegistry';
import { appendLines, followLogStream } from '../utils/logTail';
import { downloadServiceLogs } from '../utils/logDownload';
import { DOCKER_READ_TIMEOUT_MS, withReadLimit } from '../utils/readLimit';
import { errorDetail } from '../utils/apiErrors';
import { STREAMING, useConfirmedStreamNews, useStreamAnnouncement } from '../hooks/useStreamAnnouncement';
import { useApp } from '../context/useApp';
import {
  TOOLS_RESTART, isPageActionRunning, pageActionProgress, pageActionsSnapshot, subscribeServiceProgress,
} from '../utils/serviceActions';
import { scrollBehavior } from '../utils/motion';
import './ServiceCard.css';

const MAX_LOG_LINES = 500;

// Statuses of a service whose container runs: "degraded" is a running container
// whose probe failed, the case a restart is most often for. In a "crash_loop" a
// recreate is how a corrected docker/.env value reaches the container.
const RESTARTABLE = new Set(['running', 'degraded', 'crash_loop']);
// Statuses of a container whose log stream is worth following. A stopped
// container (or a finished batch job) answers the stream with its tail and
// ends it at once, which would reopen it every 2 seconds. "stopping" is followed
// too: the switch sets it at once, and the container's last lines are written
// while it shuts down. "restarting" is not: the stream of a restarting container
// ends at once, so the card would reopen it every 2 seconds. A "crash_loop" is
// followed only while its container runs (it has an uptime then), as a slow
// model load can for minutes before it dies.
const FOLLOWABLE = new Set(['running', 'starting', 'degraded', 'stopping']);
// It serves this page and cannot recreate itself (409 from restart-service).
const SELF = 'loadout-manager';
// "Max" is the backend's cap on `n` (MAX_LOG_LINES in api/services.py);
// larger values are rejected with 400, not clamped.
const EXPORT_OPTIONS = [
  { value: 100, label: '100 lines' },
  { value: 1000, label: '1000 lines' },
  { value: 5000, label: '5000 lines' },
  { value: 20000, label: 'Max (20000)' },
];

function ServiceCardExpanded({ service, serviceName }) {
  const [announcement, watch] = useStreamAnnouncement();
  const { refreshServices } = useApp();
  // For the stream's callback: a new poll must not reopen the stream.
  const statusRef = useRef(service.status);
  useEffect(() => {
    statusRef.current = service.status;
  }, [service.status]);
  const [logs, setLogs] = useState(null);
  const [logsError, setLogsError] = useState(null);
  // null until the stream first opens (or when the card does not follow one),
  // then 'live', or 'reconnecting' while a dropped stream waits for its next attempt.
  const [streamStatus, setStreamStatus] = useState(null);
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState(null);
  const [exportLines, setExportLines] = useState(5000);
  // /api/services gives no image while the service has no container.
  const hasContainer = Boolean(service.image);
  // Follow the stream only while the container is up; the effect runs again
  // (a fresh backfill, then the stream) when it comes back.
  const follow = hasContainer && (FOLLOWABLE.has(service.status)
    || (service.status === 'crash_loop' && service.uptime_seconds > 0));

  useEffect(() => {
    let cancelled = false;
    let stopStream = null;
    const news = watch(() => STREAMING.has(statusRef.current));

    const backfillThenStream = async () => {
      // Backfill the last 100 lines so the panel is populated immediately,
      // then follow the SSE endpoint for anything written after that. The
      // stream replays the same number of lines (tail=100, not the whole
      // container log) so lines written between the two requests are not lost;
      // the ones the backfill already showed are dropped by timestamp.
      let backfilled = [];
      try {
        const { lines, status, reason } = await withReadLimit(async (signal) => {
          const response = await fetch(`/api/services/${encodeURIComponent(serviceName)}/logs?n=100`, { signal });
          if (response.ok) return { lines: (await response.json()).logs || [] };
          return { status: response.status, reason: await errorDetail(response, `HTTP ${response.status}`) };
        }, DOCKER_READ_TIMEOUT_MS);
        if (lines) {
          backfilled = lines;
          if (!cancelled) {
            setLogsError(null);
            setLogs(appendLines([], backfilled, MAX_LOG_LINES));
          }
        } else {
          // Never started is a normal state, not a failure.
          if (!cancelled) {
            setLogsError(status === 404 && !hasContainer
              ? 'No logs yet: the service has no container.'
              : `Failed to load logs: ${reason}`);
          }
        }
      } catch (error) {
        if (!cancelled) setLogsError(`Failed to load logs: ${error.message}`);
      }

      // Collapsed during the first load: open no stream that nothing would close.
      if (cancelled || !follow) return;

      // A dropped stream (a restart, say) is reopened after a back-off (2s,
      // 4s ... 30s, as in the log viewer) and the replayed tail is filtered
      // against what is on screen. The lines already shown stay up while it
      // reconnects. Each stream replays only the last 100 lines, so lines
      // older than that, written during a long outage, are lost.
      stopStream = followLogStream(serviceName, {
        tail: 100,
        keep: MAX_LOG_LINES,
        shown: backfilled,
        // { seq, text } lines: each keeps its key as the window slides (#287).
        onLine: (line) => setLogs((prev) => appendLines(prev || [], [line], MAX_LOG_LINES)),
        onStatus: (next) => {
          setStreamStatus(next);
          news.onStatus(next);
        },
      });
    };

    backfillThenStream();

    return () => {
      cancelled = true;
      setStreamStatus(null);
      news.stop();
      if (stopStream) stopStream();
    };
  }, [serviceName, hasContainer, follow, watch]);

  // Pull a deeper tail than the panel shows and hand it to the browser as a
  // file. The inline view is capped at 500 lines; an export is for the cases
  // where you need the whole thing somewhere else.
  const handleExport = async () => {
    setExporting(true);
    setExportError(null);
    try {
      await downloadServiceLogs(serviceName, exportLines);
    } catch (error) {
      setExportError(`Export failed: ${error.message || error}`);
    } finally {
      setExporting(false);
    }
  };

  const formatUptime = (seconds) => {
    if (!seconds) return '—';
    const hours = Math.floor(seconds / 3600);
    const minutes = Math.floor((seconds % 3600) / 60);
    if (hours > 0) return `${hours}h ${minutes}m`;
    return `${minutes}m`;
  };

  // Silent about a stream that ends because its service is being stopped or has
  // stopped (a finished job): the line in the header says it is not followed.
  const { news } = useConfirmedStreamNews(announcement, {
    expected: follow && service.status !== 'stopping',
    refresh: refreshServices,
  });

  return (
    <div className="service-card-expanded">
      <div className="expanded-row">
        <span className="expanded-label">Image:</span>
        <span className="expanded-value">{service.image || '—'}</span>
      </div>

      <div className="expanded-row">
        <span className="expanded-label">Uptime:</span>
        <span className="expanded-value">{formatUptime(service.uptime_seconds)}</span>
      </div>

      {service.log_only_reason && (
        <div className="expanded-row">
          <span className="expanded-label">Start/stop:</span>
          <span className="expanded-value">Not from this page: {service.log_only_reason}</span>
        </div>
      )}

      <div className="expanded-logs">
        <div className="expanded-logs-header">
          Recent logs:
          {streamStatus === 'live' && <span className="logs-live">● live</span>}
          {streamStatus === 'reconnecting' && (
            <span className="logs-reconnecting">disconnected, reconnecting…</span>
          )}
          {hasContainer && !follow && (
            <span className="logs-paused">
              not following: {statusLabel(service.status).toLowerCase()}
            </span>
          )}
          <span className="logs-export-group">
            <select
              className="logs-export-select"
              value={exportLines}
              onChange={(e) => setExportLines(Number(e.target.value))}
              disabled={exporting}
              aria-label="Number of log lines to export"
            >
              {EXPORT_OPTIONS.map((o) => (
                <option key={o.value} value={o.value}>{o.label}</option>
              ))}
            </select>
            <BusyButton
              className="logs-export"
              onClick={handleExport}
              busy={exporting}
              title="Download the last N log lines as a .log file"
            >
              {exporting ? 'Exporting…' : 'Export'}
            </BusyButton>
          </span>
        </div>
        {exportError && <div className="logs-error" role="alert">{exportError}</div>}
        {/* Lines the stream brought are shown even when the first request failed. */}
        {logs && logs.length > 0 ? (
          <div className="logs-content">
            {logs.map((line) => (
              <div key={line.seq} className="log-line">
                {line.text}
              </div>
            ))}
          </div>
        ) : logsError ? (
          <div className="logs-error">{logsError}</div>
        ) : (
          // `logs` is null until the first answer.
          <div className="logs-empty">{logs ? 'No logs available' : 'Loading logs…'}</div>
        )}
        {/* Not the header: the export controls are in it. */}
        {/* Named: several cards can be open. */}
        <LiveStatus className="visually-hidden">{news && `${serviceName}: ${news}`}</LiveStatus>
      </div>
    </div>
  );
}

function ServiceCardInner({
  serviceName,
  service,
  onToggleService,
  onRestartService,
  pending,
  switching,
}) {
  // Opened from a Dashboard tile (#/tools?focus=<name>): this card starts
  // expanded and is scrolled into view. Under the HashRouter the query is part
  // of the hash, so it comes from the router, not window.location.search
  // (always empty).
  const [searchParams] = useSearchParams();
  const focused = searchParams.get('focus') === serviceName;
  const [expanded, setExpanded] = useState(focused);
  // A start/stop in flight is app state, so a remounted card is still busy.
  const toggling = Boolean(pending);
  // Set when the switch has focus during a start/stop, cleared when focus leaves
  // it: an opted-out service is unavailable once stopped, and the switch must
  // still keep focus.
  const [holdFocus, setHoldFocus] = useState(false);
  const { confirm } = useDialogs();
  const waitingFor = useServiceProgress(serviceName);
  const cardRef = useRef(null);
  const isAlwaysOn = ALWAYS_ON_SERVICES.has(serviceName);
  const isBatch = BATCH_SERVICES.has(serviceName);
  // Opted out on this host (DISABLED_SERVICES): no start, but stop while it runs.
  const switchedOn = isSwitchedOn(service.status);
  const startRefused = Boolean(service.disabled_reason) && !switchedOn;
  // Off on purpose (container not in use): shown gray, without an Open button.
  const optedOut = isOptedOut(service);
  // Shown as text on the card: a disabled toggle takes no focus and a title is mouse only.
  const reasonId = service.disabled_reason ? `svc-${serviceName}-opted-out` : undefined;
  // The active loadout's profile includes this service (GET /api/services,
  // #705). Said on the card only: start, stop and restart are gated as for any
  // other service (a GPU service is refused outside its loadout by the server).
  const loadout = service.managed_by_loadout || null;
  const loadoutId = loadout ? `svc-${serviceName}-loadout` : undefined;
  // A restart is kept outside the card (utils/serviceActions.js), so it is still
  // busy, with its latest line, after the card or the page is remounted.
  const actions = useSyncExternalStore(subscribeServiceProgress, pageActionsSnapshot);
  const restarting = isPageActionRunning(actions, TOOLS_RESTART, serviceName);
  const restartLine = pageActionProgress(actions, TOOLS_RESTART, serviceName);
  // POST /api/operations/restart-service recreates the container. Offered where
  // the switch is (not system, batch or log-only services), and only for one
  // that runs and that the server would restart: never a GPU service (the
  // loadout owns it), an opted-out one, or loadout-manager itself.
  const container = service.container || serviceName;
  const restartable = Boolean(onRestartService) && !isAlwaysOn && !isBatch && !service.log_only_reason
    && !service.disabled_reason && !service.gpu && !(service.gpus?.length > 0)
    && container !== SELF && serviceName !== SELF;
  const showRestart = restartable && (restarting || RESTARTABLE.has(service.status));

  useEffect(() => {
    if (focused) cardRef.current?.scrollIntoView?.({ block: 'center', behavior: scrollBehavior() });
  }, [focused]);

  const handleToggle = async (checked) => {
    // A label click does not focus the switch in Safari and macOS Firefox. Read
    // before the dialog takes the focus.
    const hadFocus = cardRef.current?.querySelector('input[role="switch"]') === document.activeElement;
    // Starting is harmless; stopping takes the service away from everyone using it.
    if (!checked && !(await confirm({
      title: `Stop ${serviceName}?`,
      message: 'Anything using it stops working until it is started again.',
      confirmLabel: 'Stop',
      danger: true,
    }))) {
      return;
    }
    if (hadFocus) setHoldFocus(true);
    await onToggleService(serviceName, checked);
  };

  // A remounted card: focus can reach the switch while the request still runs.
  const handleToggleFocus = () => {
    if (toggling) setHoldFocus(true);
  };

  const handleToggleBlur = (e) => {
    // Switching to another window also fires blur, but focus stays on the switch.
    if (document.activeElement !== e.target) setHoldFocus(false);
  };

  const handleRestart = async () => {
    // aria-disabled while it runs, so the button keeps focus: ignore the click.
    if (restarting) return;
    if (!(await confirm({
      title: `Restart ${serviceName}?`,
      // restart-service never recreates a database (db_gate): `docker restart` only.
      message: service.database
        ? 'It holds a database, so its container is restarted as it is, not recreated: a new image or '
          + 'docker/.env value is not applied. Anything using it is cut off until it is back.'
        : 'Its container is recreated, so a new image or docker/.env value is applied. Anything using '
          + 'it is cut off until it is back.',
      confirmLabel: 'Restart',
    }))) {
      return;
    }
    await onRestartService(serviceName, container);
  };

  const handleOpen = () => {
    const url = getServiceUrl(serviceName);
    if (url) window.open(url, '_blank');
  };

  return (
    <div
      className={`service-card ${expanded ? 'expanded' : ''}`}
      id={`svc-${serviceName}`}
      ref={cardRef}
    >
      <div className="service-card-row">
        <DotStatus status={optedOut ? 'gray' : service.status} />

        <span className="service-name">{serviceName}</span>

        {service.port && (
          <span className="service-port">:{service.port}</span>
        )}

        {service.gpus && service.gpus.length > 0 && (
          <div className="service-gpu-tags">
            {service.gpus.map((gpu) => (
              <Tag key={gpu} variant="cyan">
                GPU{gpu}
              </Tag>
            ))}
          </div>
        )}

        {/* Off on purpose, not down (the OPTED OUT badge says why): gray, whatever the container's state. */}
        <Tag variant={optedOut ? 'gray' : statusColor(service.status)}>
          {statusLabel(service.status)}
        </Tag>

        {!optedOut && statusDetail(service) && (
          <span className="service-status-detail" title={statusDetail(service)}>
            {statusDetail(service)}
          </span>
        )}

        {/* Nothing serves an opted-out app: its Caddy route answers 502 after the login. */}
        {getServiceUrl(serviceName) && !optedOut && (
          <Btn variant="gray" size="sm" onClick={handleOpen}>
            Open ↗
          </Btn>
        )}

        {isAlwaysOn ? (
          <span
            className="service-badge-system"
            title="System service — managed independently of loadouts"
          >
            SYSTEM
          </span>
        ) : isBatch ? (
          <span
            className="service-badge-batch"
            title={BATCH_HINTS[serviceName]}
          >
            BATCH
          </span>
        ) : service.log_only_reason ? (
          <span className="service-badge-logs" title={service.log_only_reason}>
            LOGS ONLY
          </span>
        ) : (
          <>
            {service.disabled_reason && (
              <span className="service-badge-logs" title={service.disabled_reason}>
                OPTED OUT
              </span>
            )}
            {showRestart && (
              <Btn
                variant="gray"
                size="sm"
                onClick={handleRestart}
                // Not `disabled` while it runs: the dialog has just given focus back
                // to this button, and a disabled one drops it to <body>.
                disabled={Boolean(switching) && !restarting}
                aria-disabled={restarting || undefined}
                aria-busy={restarting || undefined}
                aria-label={restarting ? `Restarting ${serviceName}` : `Restart ${serviceName}`}
                title={switching ? 'A loadout switch is running: restart once it is done' : undefined}
              >
                {restarting ? 'Restarting…' : 'Restart'}
              </Btn>
            )}
            <Toggle
              checked={switchedOn}
              disabled={toggling || restarting || startRefused}
              keepFocus={toggling || holdFocus}
              busy={toggling}
              onChange={handleToggle}
              onFocus={handleToggleFocus}
              onBlur={handleToggleBlur}
              aria-label={`${serviceName} running`}
              aria-describedby={[reasonId, loadoutId].filter(Boolean).join(' ') || undefined}
            />
          </>
        )}

        <button
          className="service-expand-btn"
          onClick={() => setExpanded(!expanded)}
          aria-expanded={expanded}
          aria-label={`${serviceName} details`}
          // Where the focus goes after a link to this card (RouteFocus.jsx).
          data-route-target={focused || undefined}
        >
          {expanded ? '▾' : '▸'}
        </button>
      </div>

      <LiveStatus className="service-reason">
        {waitingFor || restartLine || (restarting ? `Restarting ${serviceName}…` : null)}
      </LiveStatus>

      {service.disabled_reason && (
        <div className="service-reason" id={reasonId}>
          Opted out: {service.disabled_reason}
        </div>
      )}

      {loadout && (
        <div className="service-reason service-loadout" id={loadoutId}>
          Part of loadout {loadout}
        </div>
      )}

      {expanded && (
        <ServiceCardExpanded service={service} serviceName={serviceName} />
      )}
    </div>
  );
}

export const ServiceCard = React.memo(ServiceCardInner);
