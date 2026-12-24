import React, { useState, useEffect, useRef } from 'react';
import { useSearchParams } from 'react-router-dom';
import { Btn } from './Btn';
import { useDialogs } from '../hooks/useDialogs';
import { Toggle } from './Toggle';
import { DotStatus } from './DotStatus';
import { Tag } from './Tag';
import { getServiceUrl, ALWAYS_ON_SERVICES, BATCH_SERVICES } from '../utils/serviceRegistry';
import { createReplayFilter } from '../utils/logTail';
import { errorDetail } from '../utils/apiErrors';
import './ServiceCard.css';

const MAX_LOG_LINES = 500;
// "Max" is the backend's cap on `n` (MAX_LOG_LINES in api/services.py);
// larger values are rejected with 400, not clamped.
const EXPORT_OPTIONS = [
  { value: 100, label: '100 lines' },
  { value: 1000, label: '1000 lines' },
  { value: 5000, label: '5000 lines' },
  { value: 20000, label: 'Max (20000)' },
];

function ServiceCardExpanded({ service, serviceName }) {
  const [logs, setLogs] = useState(null);
  const [logsError, setLogsError] = useState(null);
  const [streaming, setStreaming] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState(null);
  const [exportLines, setExportLines] = useState(5000);
  const sourceRef = useRef(null);

  useEffect(() => {
    let cancelled = false;

    const backfillThenStream = async () => {
      // Backfill the last 100 lines so the panel is populated immediately,
      // then follow the SSE endpoint for anything written after that. The
      // stream replays the same number of lines (tail=100, not the whole
      // container log) so lines written between the two requests are not lost;
      // the ones the backfill already showed are dropped by timestamp.
      let backfilled = [];
      try {
        const response = await fetch(`/api/services/${serviceName}/logs?n=100`);
        if (response.ok) {
          const data = await response.json();
          backfilled = data.logs || [];
          if (!cancelled) setLogs(backfilled);
        }
      } catch {
        if (!cancelled) setLogsError('Failed to load logs');
      }

      if (cancelled) return;

      const isReplay = createReplayFilter(backfilled);
      const source = new EventSource(`/api/services/${serviceName}/logs/stream?tail=100`);
      sourceRef.current = source;

      source.onopen = () => {
        if (!cancelled) setStreaming(true);
      };

      source.onmessage = (event) => {
        if (cancelled || isReplay(event.data)) return;
        setLogs((prev) => {
          const next = [...(prev || []), event.data];
          return next.length > MAX_LOG_LINES ? next.slice(-MAX_LOG_LINES) : next;
        });
      };

      // The stream dies with the container. Fall back to the backfilled
      // lines rather than surfacing an error over content we already have.
      source.onerror = () => {
        if (!cancelled) setStreaming(false);
        source.close();
        sourceRef.current = null;
      };
    };

    backfillThenStream();

    return () => {
      cancelled = true;
      if (sourceRef.current) {
        sourceRef.current.close();
        sourceRef.current = null;
      }
    };
  }, [serviceName]);

  // Pull a deeper tail than the panel shows and hand it to the browser as a
  // file. The inline view is capped at 500 lines; an export is for the cases
  // where you need the whole thing somewhere else.
  const handleExport = async () => {
    setExporting(true);
    setExportError(null);
    try {
      const response = await fetch(`/api/services/${serviceName}/logs?n=${exportLines}`);
      if (!response.ok) {
        throw new Error(await errorDetail(response, `HTTP ${response.status}`));
      }
      const data = await response.json();
      const lines = data.logs || [];
      if (lines.length === 0) throw new Error('No log lines returned');

      const stamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);
      const blob = new Blob([lines.join('\n') + '\n'], {
        type: 'text/plain;charset=utf-8',
      });
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = `${serviceName}-${stamp}.log`;
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      URL.revokeObjectURL(url);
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

      <div className="expanded-row">
        <span className="expanded-label">CPU:</span>
        <span className="expanded-value">
          {/* GET /api/services sends no CPU figure: say so rather than show 0.0% */}
          {service.cpu_pct == null ? '—' : `${service.cpu_pct.toFixed(1)}%`}
          {service.mem_gb && ` · Memory: ${service.mem_gb.toFixed(1)} GB`}
        </span>
      </div>

      <div className="expanded-logs">
        <div className="expanded-logs-header">
          Recent logs:
          {streaming && <span className="logs-live">● live</span>}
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
            <button
              className="logs-export"
              onClick={handleExport}
              disabled={exporting}
              title="Download the last N log lines as a .log file"
            >
              {exporting ? 'Exporting…' : 'Export'}
            </button>
          </span>
        </div>
        {exportError && <div className="logs-error" role="alert">{exportError}</div>}
        {logsError ? (
          <div className="logs-error">{logsError}</div>
        ) : logs && logs.length > 0 ? (
          <div className="logs-content">
            {logs.map((line, idx) => (
              <div key={idx} className="log-line">
                {line}
              </div>
            ))}
          </div>
        ) : (
          <div className="logs-empty">No logs available</div>
        )}
      </div>
    </div>
  );
}

function ServiceCardInner({
  serviceName,
  service,
  onToggleService,
  isManaged,
  onFocus,
}) {
  // Opened from a Dashboard tile (#/tools?focus=<name>): this card starts
  // expanded and is scrolled into view. Under the HashRouter the query is part
  // of the hash, so it comes from the router, not window.location.search
  // (always empty).
  const [searchParams] = useSearchParams();
  const focused = searchParams.get('focus') === serviceName;
  const [expanded, setExpanded] = useState(focused);
  const [toggling, setToggling] = useState(false);
  const { confirm } = useDialogs();
  const cardRef = useRef(null);
  const isAlwaysOn = ALWAYS_ON_SERVICES.has(serviceName);
  const isBatch = BATCH_SERVICES.has(serviceName);

  // Handle focus from dashboard click
  useEffect(() => {
    if (onFocus) {
      onFocus(cardRef.current);
    }
  }, [onFocus]);

  useEffect(() => {
    if (focused) cardRef.current?.scrollIntoView?.({ block: 'center', behavior: 'smooth' });
  }, [focused]);

  const handleToggle = async (checked) => {
    // Starting is harmless; stopping takes the service away from everyone using it.
    if (!checked && !(await confirm({
      title: `Stop ${serviceName}?`,
      message: 'Anything using it stops working until it is started again.',
      confirmLabel: 'Stop',
      danger: true,
    }))) {
      return;
    }
    setToggling(true);
    try {
      await onToggleService(serviceName, checked);
    } finally {
      setToggling(false);
    }
  };

  const handleOpen = () => {
    const url = getServiceUrl(serviceName);
    if (url) window.open(url, '_blank');
  };

  const getStatusColor = (status) => {
    if (status === 'running') return 'green';
    if (status === 'starting' || status === 'degraded') return 'amber';
    if (status === 'error' || status === 'stopped') return 'red';
    return 'gray';
  };

  const getStatusLabel = (status) => {
    return status.charAt(0).toUpperCase() + status.slice(1);
  };

  return (
    <div
      className={`service-card ${expanded ? 'expanded' : ''} ${isManaged ? 'managed' : ''}`}
      id={`svc-${serviceName}`}
      ref={cardRef}
    >
      <div className="service-card-row">
        <DotStatus status={getStatusColor(service.status)} />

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

        <Tag variant={getStatusColor(service.status)}>
          {getStatusLabel(service.status)}
        </Tag>

        {getServiceUrl(serviceName) && (
          <Btn variant="gray" size="sm" onClick={handleOpen}>
            Open ↗
          </Btn>
        )}

        {isAlwaysOn ? (
          <span
            className="service-badge-system"
            title="System service — managed independently of loadout profiles"
          >
            SYSTEM
          </span>
        ) : isBatch ? (
          <span
            className="service-badge-batch"
            title="Batch training job — launch from the Training page, not via toggle"
          >
            BATCH
          </span>
        ) : (
          <Toggle
            checked={service.status === 'running'}
            disabled={isManaged || toggling}
            onChange={handleToggle}
            title={isManaged ? `Managed by loadout ${service.managed_by_loadout}` : ''}
            aria-label={`${serviceName} running`}
          />
        )}

        <button
          className="service-expand-btn"
          onClick={() => setExpanded(!expanded)}
          aria-expanded={expanded}
          aria-label={`${serviceName} details`}
        >
          {expanded ? '▾' : '▸'}
        </button>
      </div>

      {expanded && (
        <ServiceCardExpanded service={service} serviceName={serviceName} />
      )}

      {isManaged && (
        <div className="service-managed-tooltip">
          Managed by loadout {service.managed_by_loadout}
          <br />
          Switch profile to change
        </div>
      )}
    </div>
  );
}

export const ServiceCard = React.memo(ServiceCardInner);
