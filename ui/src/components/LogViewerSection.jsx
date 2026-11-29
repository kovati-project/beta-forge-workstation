import { useState, useEffect, useMemo, useRef } from 'react';
import { getInitialLogs } from '../utils/monitorAPI';
import { compileGrep, createReplayFilter, splitMatches } from '../utils/logTail';
import { Unavailable } from './Unavailable';
import './LogViewerSection.css';

const SERVICES = [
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

const MAX_LINES = 200;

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
  const [serviceName, setServiceName] = useState('axolotl');
  const [logLines, setLogLines] = useState([]);
  const [loadError, setLoadError] = useState(null);
  const [logLevel, setLogLevel] = useState('ALL');
  const [grepFilter, setGrepFilter] = useState('');
  const [autoScroll, setAutoScroll] = useState(true);
  const [loading, setLoading] = useState(true);

  const logContainerRef = useRef(null);

  const grep = useMemo(() => compileGrep(grepFilter), [grepFilter]);

  const filteredLines = useMemo(() => {
    let lines = logLines;
    if (logLevel !== 'ALL') lines = lines.filter((line) => getLogLevel(line) === logLevel);
    if (grep) lines = lines.filter((line) => line.search(grep) !== -1);
    return lines;
  }, [logLines, logLevel, grep]);

  // Load the last lines (GET .../logs answers {logs: [...]}), then follow the SSE
  // stream (plain lines, each in `data:`). The stream replays the same number of
  // lines, so the ones already shown are dropped by timestamp.
  useEffect(() => {
    let cancelled = false;
    let source = null;

    const load = async () => {
      setLoading(true);
      setLoadError(null);
      const data = await getInitialLogs(serviceName, MAX_LINES);
      if (cancelled) return;
      const lines = data.logs || [];
      setLogLines(lines);
      setLoadError(data.error || null);
      setLoading(false);
      if (data.error) return; // nothing to follow

      const isReplay = createReplayFilter(lines);
      source = new EventSource(`/api/services/${serviceName}/logs/stream?tail=${MAX_LINES}`);
      source.onmessage = (event) => {
        if (cancelled || isReplay(event.data)) return;
        setLogLines((prev) => [...prev, event.data].slice(-MAX_LINES));
      };
      source.onerror = () => source.close();
    };

    load();
    return () => {
      cancelled = true;
      if (source) source.close();
    };
  }, [serviceName]);

  useEffect(() => {
    if (autoScroll && logContainerRef.current) {
      logContainerRef.current.scrollTop = logContainerRef.current.scrollHeight;
    }
  }, [filteredLines, autoScroll, loading]);

  return (
    <div className="log-viewer-section">
      <div className="log-controls">
        <select
          value={serviceName}
          onChange={(e) => setServiceName(e.target.value)}
          className="service-select"
        >
          {SERVICES.map((svc) => (
            <option key={svc} value={svc}>
              {svc}
            </option>
          ))}
        </select>

        <div className="filter-buttons">
          {['ALL', 'INFO', 'WARN', 'ERROR'].map((level) => (
            <button
              key={level}
              className={`level-btn ${logLevel === level ? 'active' : ''}`}
              onClick={() => setLogLevel(level)}
            >
              {level}
            </button>
          ))}
        </div>

        <input
          type="text"
          placeholder="grep filter..."
          value={grepFilter}
          onChange={(e) => setGrepFilter(e.target.value)}
          className="grep-input"
        />

        <label className="scroll-toggle">
          <input
            type="checkbox"
            checked={autoScroll}
            onChange={(e) => setAutoScroll(e.target.checked)}
          />
          <span>Auto-scroll</span>
        </label>
      </div>

      {loading ? (
        <div className="log-content loading">Loading logs...</div>
      ) : loadError ? (
        <Unavailable what={`${serviceName} logs`} reason={loadError} />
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
            filteredLines.map((line, idx) => {
              const level = getLogLevel(line);
              const levelClass = `level-${level.toLowerCase()}`;
              return (
                <div key={idx} className={`log-line ${levelClass}`}>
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
      </div>
    </div>
  );
}
