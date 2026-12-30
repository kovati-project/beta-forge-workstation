import { useState, useEffect, useRef } from 'react';
import { getTraces } from '../utils/monitorAPI';
import { useDeliveredFailure } from '../hooks/useDeliveredFailure';
import './LLMTracesSection.css';

export const TRACE_FILTER_DEBOUNCE_MS = 300;
// Traces per page: GET /api/traces takes a limit of 1 to 500 (a 422 outside).
export const TRACES_PAGE_SIZE = 50;
// The longest name GET /api/traces takes (limits.MAX_SEARCH_TEXT; a 422 beyond).
export const TRACE_NAME_MAX_LENGTH = 512;

// GET /api/traces passes Langfuse's traces on: input and output are whatever was
// logged, a text or JSON (chat messages).
const asText = (value) => {
  if (value === null || value === undefined) return '—';
  return typeof value === 'string' ? value : JSON.stringify(value);
};

// Metadata is whatever was logged with the trace: plain values stay on one line
// (key=value), and an object or a list is shown as indented JSON, not as
// "[object Object]".
const nestedValue = (value) => value !== null && typeof value === 'object';

const metadataLine = (entries) => entries
  .map(([k, v]) => `${k}=${v === null ? 'null' : v}`)
  .join(' · ');

// Metadata that is not an object of named values is shown whole: a text as
// text, not split into its letters (0=r · 1=e …), and a list as JSON.
const metadataOf = (metadata) => {
  if (metadata === null || metadata === undefined || metadata === '') return null;
  if (Array.isArray(metadata)) return { json: JSON.stringify(metadata, null, 2) };
  if (typeof metadata !== 'object') return { text: String(metadata) };
  const entries = Object.entries(metadata);
  return {
    flat: entries.filter(([, v]) => !nestedValue(v)),
    nested: entries.filter(([, v]) => nestedValue(v)),
  };
};

const dateOf = (trace) => {
  const date = new Date(trace.timestamp ?? NaN);
  return Number.isNaN(date.getTime()) ? null : date;
};

const twoDigits = (n) => String(n).padStart(2, '0');

// A row shows the time of day of a trace from today, and the date as well for
// any other day, so that an old trace does not look like one of today's.
const rowTime = (date, now = new Date()) => {
  const time = date.toLocaleTimeString('en-US', { hour12: false });
  if (date.toDateString() === now.toDateString()) return time;
  const day = `${date.getFullYear()}-${twoDigits(date.getMonth() + 1)}-${twoDigits(date.getDate())}`;
  return `${day} ${time}`;
};

// A dash that a screen reader reads as what is missing.
const missing = (what) => (
  <>
    <span aria-hidden="true">—</span>
    <span className="visually-hidden">{what}</span>
  </>
);

// Langfuse's list gives the ids of a trace's scores, not their names or values.
const scoreCount = ({ scores }) => {
  const count = Array.isArray(scores) ? scores.length : 0;
  if (count === 0) return missing('no scores');
  return count === 1 ? '1 score' : `${count} scores`;
};

// Whether a page follows the one answered. `total` counts every match, unless
// total_is_lower_bound says the API stopped counting early (there may be more),
// and Langfuse may leave it out: then a full page may have a next one. A page
// that is not full after the API searched only the newest traces
// (searched_only_newest) is the last: asking on searches the same ones.
const hasMore = ({ page, total, lowerBound, count }) => {
  if (typeof total === 'number' && page * TRACES_PAGE_SIZE < total) return true;
  return (lowerBound || typeof total !== 'number') && count >= TRACES_PAGE_SIZE;
};

// The latency filters are applied by the API, to the newest traces only.
const onlyNewest = (searched) => `only the newest ${searched} traces searched`;

const pageSummary = ({ page, total, lowerBound, count, searched }) => {
  if (searched !== null) {
    if (count === 0) {
      return page > 1 ? `No more matches · page ${page} · ${onlyNewest(searched)}`
        : `Showing 0 traces · ${onlyNewest(searched)}`;
    }
    const first = (page - 1) * TRACES_PAGE_SIZE + 1;
    const pages = Math.max(1, Math.ceil(total / TRACES_PAGE_SIZE));
    return `Showing ${first}–${first + count - 1} of ${total} · page ${page} of ${pages}`
      + ` · ${onlyNewest(searched)}`;
  }
  if (count === 0) return page > 1 ? `No more traces · page ${page}` : 'Showing 0 traces';
  const first = (page - 1) * TRACES_PAGE_SIZE + 1;
  const range = `${first}–${first + count - 1}`;
  if (typeof total !== 'number') return `Showing ${range} · page ${page}`;
  const of = `${total}${lowerBound ? '+' : ''}`;
  const pages = lowerBound ? '' : ` of ${Math.max(1, Math.ceil(total / TRACES_PAGE_SIZE))}`;
  return `Showing ${range} of ${of} traces · page ${page}${pages}`;
};

export function LLMTracesSection() {
  const [traces, setTraces] = useState([]);
  const [unavailable, setUnavailable] = useState(null);
  const [loading, setLoading] = useState(true);
  const [expandedId, setExpandedId] = useState(null);
  const [revealedId, setRevealedId] = useState(null);
  const [filters, setFilters] = useState({
    name: '',
    min_latency: 0,
  });
  const [page, setPage] = useState(1);
  // Retry asks for the same filters and page again.
  const [tries, setTries] = useState(0);
  // The request the list on screen answers (filters, page, tries), with the API's
  // count of all pages.
  const [answer, setAnswer] = useState({
    filters: null, page: 1, tries: 0, total: null, lowerBound: false, count: 0, searched: null,
  });
  // Until the answer to the current filters, page and try is in, the list on
  // screen is an older one: Next would count from the wrong page (a page 3 of a
  // new filter, or page 4 after Previous from 3), so it waits, and a double
  // click moves one page.
  const current = answer.filters === filters && answer.page === page && answer.tries === tries;
  const busy = !current;
  const canPrevious = page > 1;
  const canNext = current && unavailable === null && hasMore(answer);
  // A filter change starts again at page 1.
  const changeFilter = (patch) => {
    setFilters((p) => ({ ...p, ...patch }));
    setPage(1);
  };
  const goTo = (next) => {
    setPage(next);
    setExpandedId(null);
    setRevealedId(null);
  };
  // After a Retry that worked its button goes away: if focus is still on it when
  // the answer arrives, it moves to the heading rather than to <body>. Focus the
  // user moved elsewhere meanwhile (a filter box, say) is left alone.
  const heading = useRef(null);
  const retryButton = useRef(null);
  const retry = () => setTries((n) => n + 1);

  // Typing in a filter box asks once the typing pauses (TRACE_FILTER_DEBOUNCE_MS),
  // a newer request aborts the older one so a slow answer cannot replace a newer
  // list, and the list on screen stays while the next one loads (#287). Previous
  // and Next ask at once.
  // "Unavailable" after a filter change or a page change answers the user, so it
  // is an alert, read again on a repeat; on the first load it is page content.
  const failed = useDeliveredFailure();
  const { deliver, forget } = failed;
  const firstLoad = useRef(true);
  const askedFilters = useRef(filters);
  useEffect(() => {
    const controller = new AbortController();
    const asked = !firstLoad.current;
    const typed = askedFilters.current !== filters;
    askedFilters.current = filters;
    const wait = asked && typed ? TRACE_FILTER_DEBOUNCE_MS : 0;
    firstLoad.current = false;
    const timer = setTimeout(async () => {
      try {
        const data = await getTraces(
          { ...filters, page, limit: TRACES_PAGE_SIZE },
          { signal: controller.signal },
        );
        if (controller.signal.aborted) return;
        const down = data.available === false;
        const list = data.traces || [];
        setTraces(list);
        setAnswer({
          filters,
          page,
          tries,
          total: down ? null : data.total,
          lowerBound: data.total_is_lower_bound === true,
          count: list.length,
          searched: !down && Number.isInteger(data.searched_only_newest)
            && typeof data.total === 'number' ? data.searched_only_newest : null,
        });
        setUnavailable(down ? data.reason || 'Langfuse is unavailable' : null);
        setLoading(false);
        if (down && asked) deliver('traces');
        else forget();
        if (!down && retryButton.current && document.activeElement === retryButton.current) {
          heading.current?.focus();
        }
      } catch {
        // aborted: a newer request (or unmount) replaced this one
      }
    }, wait);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [filters, page, tries, deliver, forget]);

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
        <h3 ref={heading} tabIndex={-1}>LLM Traces</h3>
        <span className="source">from Langfuse</span>
        <div className="filter-controls">
          <input
            type="text"
            placeholder="Exact name..."
            aria-label="Filter by exact name"
            title="Shows the traces with exactly this name, capitals included"
            maxLength={TRACE_NAME_MAX_LENGTH}
            className="filter-input"
            onChange={(e) => changeFilter({ name: e.target.value })}
          />
          <input
            type="number"
            placeholder="Min latency (s)"
            aria-label="Minimum latency in seconds"
            className="filter-input"
            onChange={(e) =>
              changeFilter({ min_latency: parseFloat(e.target.value) || 0 })
            }
          />
        </div>
      </div>

      {loading && traces.length === 0 ? (
        <div className="loading">Loading traces...</div>
      ) : unavailable ? (
        <div className="traces-failed">
          <div key={failed.key('traces')} className="empty" role={failed.role('traces')}>
            Traces unavailable: {unavailable}
          </div>
          <button
            type="button"
            ref={retryButton}
            className="page-btn"
            onClick={() => { if (!busy) retry(); }}
            aria-disabled={busy || undefined}
          >
            {busy ? 'Loading…' : 'Retry'}
          </button>
        </div>
      ) : traces.length === 0 ? (
        <div className="empty">
          {answer.searched !== null
            ? `${answer.page > 1 ? 'No more matches' : 'No match'} in the newest ${answer.searched} traces; older traces were not searched`
            : answer.page > 1 ? 'No more traces' : 'No traces found'}
          {answer.filters?.name ? '. The name filter matches whole names only.' : ''}
        </div>
      ) : (
        <div className="traces-list" aria-busy={busy || undefined}>
          {traces.map((trace) => {
            // Langfuse can leave the latency out: a dash, not a crashed page.
            const timed = typeof trace.latency === 'number';
            const latencyColor = timed ? getLatencyColor(trace.latency) : null;
            const date = dateOf(trace);
            const isExpanded = expandedId === trace.id;
            const isRevealed = revealedId === trace.id;
            const detailsId = `trace-details-${trace.id}`;
            const metadata = metadataOf(trace.metadata);

            return (
              <div key={trace.id} className="trace-item">
                <button
                  type="button"
                  className={`trace-row ${isExpanded ? 'expanded' : ''}`}
                  aria-expanded={isExpanded}
                  aria-controls={isExpanded ? detailsId : undefined}
                  onClick={() => {
                    setExpandedId(isExpanded ? null : trace.id);
                    setRevealedId(null); // a row that is opened again starts hidden
                  }}
                >
                  <span className="toggle" aria-hidden="true">{isExpanded ? '▾' : '▸'}</span>
                  <span className="time" title={date?.toLocaleString()}>
                    {date ? rowTime(date) : '—'}
                  </span>
                  <span className="trace-name" title={trace.name ? `Name: ${trace.name}` : 'Name'}>
                    {trace.name || missing('no name')}
                  </span>
                  <span className={timed ? `latency latency-${latencyColor.slice(2)}` : 'latency'}>
                    {timed ? `${trace.latency.toFixed(2)}s${trace.latency > 5 ? ' ⚠' : ''}` : '—'}
                  </span>
                  <span className="trace-scores" title="Scores">{scoreCount(trace)}</span>
                </button>

                {isExpanded && (
                  <div className="trace-details" id={detailsId}>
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

                    {metadata && (
                      <div className="detail-row">
                        <span className="detail-label">Metadata:</span>
                        <div className="detail-value metadata">
                          {metadata.text !== undefined && <div>{metadata.text}</div>}
                          {metadata.json !== undefined && <pre>{metadata.json}</pre>}
                          {metadata.flat?.length > 0 && <div>{metadataLine(metadata.flat)}</div>}
                          {metadata.nested?.map(([k, v]) => (
                            <div key={k} className="metadata-nested">
                              <span className="metadata-key">{k}:</span>
                              <pre>{JSON.stringify(v, null, 2)}</pre>
                            </div>
                          ))}
                        </div>
                      </div>
                    )}

                    {/* The row shows the time of day; the date was only in its tooltip. */}
                    {date && (
                      <div className="detail-row">
                        <span className="detail-label">Time:</span>
                        <span className="detail-value">{date.toLocaleString()}</span>
                      </div>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {/* aria-disabled, not disabled, so a button that turns off keeps focus */}
      <nav className="pagination" aria-label="Trace pages">
        <button
          type="button"
          className="page-btn"
          onClick={() => { if (canPrevious) goTo(page - 1); }}
          aria-disabled={!canPrevious || undefined}
        >
          Previous
        </button>
        <span className="page-range" aria-live="polite">
          {busy && !loading ? `Loading page ${page}…`
            : unavailable ? `Page ${page}` : pageSummary(answer)}
        </span>
        <button
          type="button"
          className="page-btn"
          onClick={() => { if (canNext) goTo(page + 1); }}
          aria-disabled={!canNext || undefined}
        >
          Next
        </button>
      </nav>
    </div>
  );
}
