import { useState, useEffect, useMemo, useRef } from 'react';
import { useSharedServices } from '../hooks/useSharedServices';
import { getInitialLogs } from '../utils/monitorAPI';
import { downloadServiceLogs } from '../utils/logDownload';
import {
  BACKFILL_LINES, MAX_LINES, appendLines, compileGrep, createReplayFilter, reconnectDelay, splitMatches,
} from '../utils/logTail';
import { Unavailable } from './Unavailable';
import { useDeliveredFailure } from '../hooks/useDeliveredFailure';
import './LogViewerSection.css';

const DEFAULT_SERVICE = 'axolotl';

// Offered until GET /api/services has answered, and when it cannot.
const FALLBACK_SERVICES = [
  'axolotl',
  'vllm-4gpu',
  'vllm-embed',
  'vllm-pair-a',
  'vllm-pair-b',
  'vllm-huihui',
  'vllm-huihui-coder',
  'vllm-huihui-fp8',
  'vllm-huihui-coder-fp8',
  'whisper-stt',
  'piper-tts',
];

// The names the log endpoints accept are the ones GET /api/services reports (both
// use the backend's SERVICE_MAP); `image` is null when a service has no container,
// so there is no log to fetch. The default and the selected name are always offered:
// they show as unavailable without a container, and axolotl, a batch job that often
// has none, can still be chosen again after looking at another service.
function logServiceOptions(services, selected) {
  const found = Object.keys(services).filter((name) => services[name].image);
  const names = found.length > 0 ? found : FALLBACK_SERVICES;
  return [...new Set([...names, DEFAULT_SERVICE, selected])].sort();
}

const STATUS_TEXT = {
  connecting: 'connecting...',
  live: 'live',
  reconnecting: 'disconnected, reconnecting...',
};

// Parse log level from line
const getLogLevel = (line) => {
  if (line.toUpperCase().includes('ERROR') || line.includes('❌'))
    return 'ERROR';
  if (line.toUpperCase().includes('WARN') || line.includes('⚠')) return 'WARN';
  if (line.toUpperCase().includes('INFO') || line.includes('ℹ'))
    return 'INFO';
  return 'DEBUG';
};

export function LogViewerSection() {
  const [serviceName, setServiceName] = useState(DEFAULT_SERVICE);
  const [logLines, setLogLines] = useState([]);
  const [loadError, setLoadError] = useState(null);
  const [logLevel, setLogLevel] = useState('ALL');
  const [grepFilter, setGrepFilter] = useState('');
  const [autoScroll, setAutoScroll] = useState(true);
  const [loading, setLoading] = useState(true);
  const [status, setStatus] = useState('connecting');
  const [downloading, setDownloading] = useState(() => new Set()); // services being saved
  const [downloadErrors, setDownloadErrors] = useState({}); // service -> message

  const failed = useDeliveredFailure(); // the logs of a service picked here
  const { deliver } = failed;
  const picked = useRef(false); // a service was chosen: a failed load is news

  const { services } = useSharedServices(); // the app's /api/services poll
  const serviceOptions = logServiceOptions(services, serviceName);

  const logContainerRef = useRef(null);

  const grep = useMemo(() => compileGrep(grepFilter), [grepFilter]);

  // logLines are { seq, text } (appendLines), so each line keeps its key.
  const filteredLines = useMemo(() => {
    let lines = logLines;
    if (logLevel !== 'ALL') lines = lines.filter((line) => getLogLevel(line.text) === logLevel);
    if (grep) lines = lines.filter((line) => line.text.search(grep) !== -1);
    return lines;
  }, [logLines, logLevel, grep]);

  // Load the last lines (GET .../logs answers {logs: [...]}), then follow the SSE
  // stream (plain lines, each in `data:`). Each stream request replays the last
  // BACKFILL_LINES lines, so the ones already shown are dropped by timestamp.
  // EventSource would reconnect by itself and replay that tail every time; instead
  // an error closes it and a new one is opened after a back-off (2s, 4s ... 30s),
  // filtered against what is on screen, so a reconnect never repeats lines (lines
  // older than the replayed tail that were written during a long outage are lost).
  useEffect(() => {
    let cancelled = false;
    let source = null;
    let timer = null;
    let attempt = 0;
    let shown = []; // what is on screen, for the replay filter

    const connect = () => {
      if (cancelled) return;
      const isReplay = createReplayFilter(shown);
      const es = new EventSource(`/api/services/${encodeURIComponent(serviceName)}/logs/stream?tail=${BACKFILL_LINES}`);
      source = es;
      es.onopen = () => {
        attempt = 0;
        if (!cancelled) setStatus('live');
      };
      es.onmessage = (event) => {
        if (cancelled || isReplay(event.data)) return;
        shown = [...shown, event.data].slice(-MAX_LINES);
        setLogLines((prev) => appendLines(prev, [event.data], MAX_LINES));
      };
      es.onerror = () => {
        es.close();
        source = null;
        if (cancelled) return;
        setStatus('reconnecting');
        timer = setTimeout(connect, reconnectDelay(attempt));
        attempt += 1;
      };
    };

    const load = async () => {
      setLoading(true);
      setLoadError(null);
      setStatus('connecting');
      const data = await getInitialLogs(serviceName, BACKFILL_LINES);
      if (cancelled) return;
      const lines = data.logs || [];
      shown = lines.slice(-MAX_LINES);
      setLogLines(appendLines([], shown, MAX_LINES));
      setLoadError(data.error || null);
      setLoading(false);
      if (data.error && picked.current) deliver(serviceName);
      if (data.error) return; // nothing to follow
      connect();
    };

    load();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
      if (source) source.close();
    };
  }, [serviceName, deliver]);

  useEffect(() => {
    if (autoScroll && logContainerRef.current) {
      logContainerRef.current.scrollTop = logContainerRef.current.scrollHeight;
    }
  }, [filteredLines, autoScroll, loading]);

  const clearDownloadError = (service) => {
    setDownloadErrors((prev) => ({ ...prev, [service]: null }));
  };

  // A failure that was on screen is not shown again after switching back.
  const selectService = (name) => {
    clearDownloadError(serviceName);
    // The last service's failure must not show under this name.
    setLoadError(null);
    setLoading(true);
    failed.forget();
    picked.current = true;
    setServiceName(name);
  };

  // Saves as many lines as the panel can hold, unaffected by the level and grep filters.
  // Busy and error state belong to the service being saved, which need not be the
  // selected one by the time the request ends.
  const handleDownload = async () => {
    const service = serviceName;
    setDownloading((prev) => new Set(prev).add(service));
    clearDownloadError(service);
    try {
      await downloadServiceLogs(service, MAX_LINES);
    } catch (error) {
      setDownloadErrors((prev) => ({ ...prev, [service]: `Download failed: ${error.message || error}` }));
    } finally {
      setDownloading((prev) => {
        const next = new Set(prev);
        next.delete(service);
        return next;
      });
    }
  };

  const isDownloading = downloading.has(serviceName);

  return (
    <div className="log-viewer-section">
      <div className="log-controls">
        <select
          value={serviceName}
          onChange={(e) => selectService(e.target.value)}
          className="service-select"
          aria-label="Service"
        >
          {serviceOptions.map((svc) => (
            <option key={svc} value={svc}>
              {svc}
            </option>
          ))}
        </select>

        <div className="filter-buttons" role="group" aria-label="Log level">
          {['ALL', 'INFO', 'WARN', 'ERROR'].map((level) => (
            <button
              key={level}
              className={`level-btn ${logLevel === level ? 'active' : ''}`}
              onClick={() => setLogLevel(level)}
              aria-pressed={logLevel === level}
            >
              {level}
            </button>
          ))}
        </div>

        <input
          type="text"
          placeholder="grep: text or /regex/"
          title="Shows lines containing this text. Write /pattern/ for a regular expression."
          value={grepFilter}
          onChange={(e) => setGrepFilter(e.target.value)}
          className="grep-input"
          aria-label="Filter lines containing"
        />

        <label className="scroll-toggle">
          <input
            type="checkbox"
            checked={autoScroll}
            onChange={(e) => setAutoScroll(e.target.checked)}
          />
          <span>Auto-scroll</span>
        </label>

        <button
          type="button"
          className="log-download"
          onClick={handleDownload}
          disabled={isDownloading}
          title={`Save the last ${MAX_LINES} log lines of this service as a .log file`}
        >
          {isDownloading ? 'Downloading…' : 'Download'}
        </button>
      </div>

      {downloadErrors[serviceName] && (
        <div className="log-download-error" role="alert">{downloadErrors[serviceName]}</div>
      )}

      {loading ? (
        <div className="log-content loading">Loading logs...</div>
      ) : loadError ? (
        <Unavailable role={failed.role(serviceName)} what={`${serviceName} logs`} reason={loadError} />
      ) : (
        <div
          ref={logContainerRef}
          className="log-content"
          onScroll={() => {
            // Disable auto-scroll if user scrolls up
            if (logContainerRef.current) {
              const { scrollTop, scrollHeight, clientHeight } =
                logContainerRef.current;
              if (scrollTop < scrollHeight - clientHeight - 10) {
                setAutoScroll(false);
              } else {
                setAutoScroll(true);
              }
            }
          }}
        >
          {filteredLines.length === 0 ? (
            <div className="no-logs">
              {logLines.length === 0 ? 'No log lines yet' : 'No logs match filters'}
            </div>
          ) : (
            filteredLines.map(({ seq, text: line }) => {
              const level = getLogLevel(line);
              const levelClass = `level-${level.toLowerCase()}`;
              return (
                <div key={seq} className={`log-line ${levelClass}`}>
                  <span>
                    {splitMatches(line, grep).map((part, i) => (
                      part.match
                        ? <mark key={i} className="grep-highlight">{part.text}</mark>
                        : part.text
                    ))}
                  </span>
                </div>
              );
            })
          )}
        </div>
      )}

      <div className="log-footer">
        Showing {filteredLines.length} of {logLines.length} lines
        {!loadError && (
          <span className={`log-status ${status}`}> · {STATUS_TEXT[status]}</span>
        )}
      </div>
    </div>
  );
}
