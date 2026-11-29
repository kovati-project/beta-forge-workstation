import { useState, useEffect, useMemo, useRef } from 'react';
import { getInitialLogs } from '../utils/monitorAPI';
import { createReplayFilter } from '../utils/logTail';
import {
  BACKFILL_LINES,
  MAX_LINES,
  appendLines,
  compileGrep,
  filterLines,
  getLogLevel,
  highlightParts,
  reconnectDelay,
} from '../utils/logView';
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

const STATUS_TEXT = {
  connecting: 'connecting...',
  live: 'live',
  reconnecting: 'disconnected, retrying...',
};

export function LogViewerSection() {
  const [serviceName, setServiceName] = useState('axolotl');
  const [lines, setLines] = useState([]); // [{id, text}], oldest first
  const [logLevel, setLogLevel] = useState('ALL');
  const [grepFilter, setGrepFilter] = useState('');
  const [autoScroll, setAutoScroll] = useState(true);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(null);
  const [status, setStatus] = useState('connecting');

  const logContainerRef = useRef(null);

  // Backfill the last lines, then follow the stream. The stream is asked for the
  // same number of lines (?tail=, not the whole container log) so lines written
  // between the two requests are not lost, and the ones already shown are dropped
  // by timestamp. EventSource would reconnect by itself and replay that tail each
  // time; instead an error closes it and a new one is opened after a backoff, again
  // filtered against what is on screen, so a reconnect never repeats lines.
  useEffect(() => {
    let cancelled = false;
    let source = null;
    let timer = null;
    let attempt = 0;
    let nextId = 0;
    let shown = []; // the texts on screen, for the replay filter

    const add = (texts) => {
      if (texts.length === 0) return;
      const firstId = nextId;
      nextId += texts.length;
      shown = [...shown, ...texts].slice(-MAX_LINES);
      setLines((prev) => appendLines(prev, texts, firstId, MAX_LINES).lines);
    };

    const connect = () => {
      if (cancelled) return;
      const isReplay = createReplayFilter(shown);
      const es = new EventSource(
        `/api/services/${encodeURIComponent(serviceName)}/logs/stream?tail=${BACKFILL_LINES}`
      );
      source = es;
      es.onopen = () => {
        attempt = 0;
        if (cancelled) return;
        setStatus('live');
        setLoadError(null); // the backfill failed but the container is there now
      };
      es.onmessage = (event) => {
        if (cancelled || isReplay(event.data)) return;
        add([event.data]);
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

    const start = async () => {
      setLoading(true);
      setLoadError(null);
      setStatus('connecting');
      setLines([]);
      const data = await getInitialLogs(serviceName, BACKFILL_LINES);
      if (cancelled) return;
      setLoadError(data.error || null);
      add(data.lines);
      setLoading(false);
      connect();
    };
    start();

    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
      if (source) source.close();
    };
  }, [serviceName]);

  const grep = useMemo(() => compileGrep(grepFilter), [grepFilter]);
  const visible = useMemo(() => filterLines(lines, logLevel, grep), [lines, logLevel, grep]);

  // Keep the newest line in view while auto-scroll is on.
  useEffect(() => {
    const el = logContainerRef.current;
    if (autoScroll && el) el.scrollTop = el.scrollHeight;
  }, [visible, autoScroll, loading]);

  const onScroll = () => {
    const el = logContainerRef.current;
    if (!el) return;
    // Scrolling up pauses auto-scroll; coming back to the bottom resumes it.
    setAutoScroll(el.scrollTop >= el.scrollHeight - el.clientHeight - 10);
  };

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

      {loadError && <div className="log-error">{loadError}</div>}

      {loading ? (
        <div className="log-content loading">Loading logs...</div>
      ) : (
        <div ref={logContainerRef} className="log-content" onScroll={onScroll}>
          {visible.length === 0 ? (
            <div className="no-logs">
              {lines.length === 0 ? 'No log lines yet' : 'No logs match filters'}
            </div>
          ) : (
            visible.map((line) => (
              <div key={line.id} className={`log-line level-${getLogLevel(line.text).toLowerCase()}`}>
                {highlightParts(line.text, grep).map((part, i) =>
                  part.match ? (
                    <mark key={i} className="grep-highlight">
                      {part.text}
                    </mark>
                  ) : (
                    <span key={i}>{part.text}</span>
                  )
                )}
              </div>
            ))
          )}
        </div>
      )}

      <div className="log-footer">
        Showing {visible.length} of {lines.length} lines · {STATUS_TEXT[status]}
      </div>
    </div>
  );
}
