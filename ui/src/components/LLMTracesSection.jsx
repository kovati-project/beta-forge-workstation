import { useState, useEffect, useRef } from 'react';
import { getTraces } from '../utils/monitorAPI';
import { useDeliveredFailure } from '../hooks/useDeliveredFailure';
import './LLMTracesSection.css';

export const TRACE_FILTER_DEBOUNCE_MS = 300;

// GET /api/traces passes Langfuse's traces on: input and output are whatever was
// logged, a text or JSON (chat messages).
const asText = (value) => {
  if (value === null || value === undefined) return '—';
  return typeof value === 'string' ? value : JSON.stringify(value);
};

const dateOf = (trace) => {
  const date = new Date(trace.timestamp ?? NaN);
  return Number.isNaN(date.getTime()) ? null : date;
};

export function LLMTracesSection() {
  const [traces, setTraces] = useState([]);
  const [unavailable, setUnavailable] = useState(null);
  const [loading, setLoading] = useState(true);
  const [expandedId, setExpandedId] = useState(null);
  const [revealedId, setRevealedId] = useState(null);
  const [filters, setFilters] = useState({
    model: '',
    min_latency: 0,
  });

  // Typing in a filter box asks once the typing pauses (TRACE_FILTER_DEBOUNCE_MS),
  // a newer request aborts the older one so a slow answer cannot replace a newer
  // list, and the list on screen stays while the next one loads (#287).
  // "Unavailable" after a filter change answers the user, so it is an alert, read
  // again on a repeat; on the first load it is page content.
  const failed = useDeliveredFailure();
  const { deliver, forget } = failed;
  const firstLoad = useRef(true);
  useEffect(() => {
    const controller = new AbortController();
    const asked = !firstLoad.current;
    const wait = asked ? TRACE_FILTER_DEBOUNCE_MS : 0;
    firstLoad.current = false;
    const timer = setTimeout(async () => {
      try {
        const data = await getTraces(filters, { signal: controller.signal });
        if (controller.signal.aborted) return;
        const down = data.available === false;
        setTraces(data.traces || []);
        setUnavailable(down ? data.reason || 'Langfuse is unavailable' : null);
        setLoading(false);
        if (down && asked) deliver('traces');
        else forget();
      } catch {
        // aborted: a newer request (or unmount) replaced this one
      }
    }, wait);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [filters, deliver, forget]);

  const getLatencyColor = (latency) => {
    if (latency < 2) return '--cyan';
    if (latency < 5) return '--amber';
    return '--red';
  };

  const handleToggleReveal = (id) => {
    setRevealedId(revealedId === id ? null : id);
  };

  return (
    <div className="llm-traces-section">
      <div className="section-header">
        <h3>LLM Traces</h3>
        <span className="source">from Langfuse</span>
        <div className="filter-controls">
          <input
            type="text"
            placeholder="Model filter..."
            aria-label="Filter by model"
            className="filter-input"
            onChange={(e) =>
              setFilters((p) => ({ ...p, model: e.target.value }))
            }
          />
          <input
            type="number"
            placeholder="Min latency (s)"
            aria-label="Minimum latency in seconds"
            className="filter-input"
            onChange={(e) =>
              setFilters((p) => ({
                ...p,
                min_latency: parseFloat(e.target.value) || 0,
              }))
            }
          />
        </div>
      </div>

      {loading && traces.length === 0 ? (
        <div className="loading">Loading traces...</div>
      ) : unavailable ? (
        <div key={failed.key('traces')} className="empty" role={failed.role('traces')}>
          Traces unavailable: {unavailable}
        </div>
      ) : traces.length === 0 ? (
        <div className="empty">No traces found</div>
      ) : (
        <div className="traces-list">
          {traces.map((trace) => {
            // Langfuse can leave the latency out: a dash, not a crashed page.
            const timed = typeof trace.latency === 'number';
            const latencyColor = timed ? getLatencyColor(trace.latency) : null;
            const date = dateOf(trace);
            const isExpanded = expandedId === trace.id;
            const isRevealed = revealedId === trace.id;

            return (
              <div key={trace.id} className="trace-item">
                <button
                  className={`trace-row ${isExpanded ? 'expanded' : ''}`}
                  onClick={() => {
                    setExpandedId(isExpanded ? null : trace.id);
                    setRevealedId(null); // a row that is opened again starts hidden
                  }}
                >
                  <span className="toggle">{isExpanded ? '▾' : '▸'}</span>
                  <span className="time" title={date?.toLocaleString()}>
                    {date ? date.toLocaleTimeString('en-US', { hour12: false }) : '—'}
                  </span>
                  <span className="model">{trace.model}</span>
                  <span className="tokens" title="Prompt tokens">
                    {trace.prompt_tokens?.toLocaleString() ?? '—'} in
                  </span>
                  <span className="tokens" title="Completion tokens">
                    {trace.completion_tokens?.toLocaleString() ?? '—'} out
                  </span>
                  <span className={timed ? `latency latency-${latencyColor.slice(2)}` : 'latency'}>
                    {timed ? `${trace.latency.toFixed(2)}s${trace.latency > 5 ? ' ⚠' : ''}` : '—'}
                  </span>
                  <span className="score">{trace.score || '—'}</span>
                </button>

                {isExpanded && (
                  <div className="trace-details">
                    <div className="detail-row">
                      <span className="detail-label">Prompt:</span>
                      <span className={`detail-value ${isRevealed ? 'revealed' : 'redacted'}`}>
                        {isRevealed
                          ? asText(trace.input)
                          : '██████████████████ (hidden: press Reveal)'}
                      </span>
                      <button
                        className="reveal-btn"
                        onClick={() => handleToggleReveal(trace.id)}
                      >
                        {isRevealed ? 'Redact' : 'Reveal'}
                      </button>
                    </div>

                    <div className="detail-row">
                      <span className="detail-label">Completion:</span>
                      <span className={`detail-value ${isRevealed ? 'revealed' : 'redacted'}`}>
                        {isRevealed
                          ? asText(trace.output)
                          : '██████████████████'}
                      </span>
                    </div>

                    {trace.metadata && (
                      <div className="detail-row">
                        <span className="detail-label">Metadata:</span>
                        <span className="detail-value">
                          {Object.entries(trace.metadata)
                            .map(([k, v]) => `${k}=${v}`)
                            .join(' · ')}
                        </span>
                      </div>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      <div className="pagination">
        Showing {traces.length} traces
      </div>
    </div>
  );
}
