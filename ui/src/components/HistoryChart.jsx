import { useState } from 'react';
import {
  formatAxisValue,
  formatTime,
  formatValue,
  isolatedPoints,
  linePath,
  nearestPoint,
  splitSegments,
  yDomain,
  yTicks,
} from '../utils/historyChart';
import './HistoryChart.css';

// Plain SVG line chart, one line per series (no chart library). Colours come from
// the theme tokens through the .hc-s0 .. .hc-s3 classes.
const W = 480;
const H = 170;
const M = { left: 40, right: 10, top: 8, bottom: 20 };
const PLOT_W = W - M.left - M.right;
const PLOT_H = H - M.top - M.bottom;
const SERIES_CLASSES = 4;
const STALE_STEPS = 2; // a point may be missing at the end: the newest scrape is not in yet
const PAGE_POINTS = 10; // Page Up and Page Down

// What a keyboard selection holds: the time and every series' value then. It is
// kept as it was read, because the API counts its time steps back from "now": a
// refresh recomputes them, and looking the time up again would change the figures
// (and have a screen reader say them) without a key being pressed.
const readingAt = (series, t, tolerance) => ({
  t,
  values: Object.fromEntries(Object.entries(series).map(
    ([k, points]) => [k, nearestPoint(points, t, tolerance)?.[1] ?? null],
  )),
});

/**
 * Props
 *   title      chart heading
 *   metric     one entry of the history API's `metrics`: {unit, series, thresholds,
 *              error (its query failed), not_shown (keys left out)}
 *   start,end  window in unix seconds; step: seconds between points
 *   labelFor   (seriesKey) => legend text
 *   floor      minimum top of the Y axis (100 for percent, a card's VRAM)
 *   old        the answer is not the newest: a refresh failed since
 *   colorFor   (seriesKey) => number picking the line colour; defaults to the
 *              position, so GPU charts pass the GPU index to keep a GPU's colour
 *              the same on every chart even when another GPU has no data
 */
export function HistoryChart({ title, metric, start, end, step, labelFor, floor = 0, colorFor, old = false }) {
  const [hoverT, setHoverT] = useState(null);
  // The keyboard's selection: null while the chart has no focus.
  const [picked, setPicked] = useState(null);
  // The slider's numbers are seconds from here. Browsers hand them to a screen
  // reader as 32-bit floats, which round a unix time by up to a minute. Fixed, so
  // that a selection keeps its number when the window moves on.
  const [origin] = useState(start);

  const unit = metric?.unit || '';
  const series = metric?.series || {};
  const thresholds = metric?.thresholds || [];
  const keys = Object.keys(series);
  // Lines close together (83 and 90 °C) would print their labels on top of each
  // other: every label but the highest goes under its line.
  const sortedThresholds = [...thresholds].sort((a, b) => a.value - b.value);
  const colorOf = (k, i) => (colorFor ? colorFor(k) : i) % SERIES_CLASSES;

  const header = (
    <div className="hc-header">
      <span className="hc-title">{title}</span>
      {unit && <span className="hc-unit">{unit}</span>}
    </div>
  );

  // Every time at which some series has a point: where the arrow keys stop.
  const times = [...new Set(keys.flatMap((k) => series[k].map((p) => p[0])))].sort((a, b) => a - b);
  // The data went away from under the focus, which fires no blur.
  if (picked && !times.length) setPicked(null);

  if (!keys.length) {
    return (
      <div className="hc">
        {header}
        <div className="hc-empty">
          {metric?.error ? `Could not be read: ${metric.error}` : 'No data for this window'}
        </div>
      </div>
    );
  }

  const [yMin, yMax] = yDomain(series, thresholds, floor);
  const span = Math.max(1, end - start);
  const sx = (t) => M.left + ((t - start) / span) * PLOT_W;
  const sy = (v) => M.top + PLOT_H - ((v - yMin) / (yMax - yMin)) * PLOT_H;
  const withDate = span > 12 * 3600 - 1;

  const onMove = (e) => {
    const rect = e.currentTarget.getBoundingClientRect();
    if (!rect.width) return;
    const frac = (e.clientX - rect.left) / rect.width;
    setHoverT(start + Math.min(1, Math.max(0, frac)) * span);
  };

  const first = times[0];
  const last = times[times.length - 1];
  const read = (t) => readingAt(series, t, step / 2);
  // What the slider says: the selection as it was read, also once its time has left
  // the window, or the newest point while there is none.
  const current = times.length ? picked ?? read(last) : null;

  // The crosshair and tooltip: under the pointer, else at the keyboard's selection.
  let cursor = null;
  if (hoverT !== null) {
    const near = keys
      .map((k, i) => ({ key: k, cls: colorOf(k, i), point: nearestPoint(series[k], hoverT, step * 1.5) }))
      .filter((h) => h.point);
    if (near.length) cursor = { t: near[0].point[0], rows: near.map((h) => ({ ...h, value: h.point[1] })) };
  } else if (picked?.shown) {
    // The series that were read; a line that is still drawn keeps its colour.
    const rows = Object.entries(picked.values)
      .map(([k, value], i) => ({ key: k, cls: colorOf(k, keys.includes(k) ? keys.indexOf(k) : i), value }))
      .filter((r) => r.value !== null);
    if (rows.length) cursor = { t: picked.t, rows };
  }
  // A held time can be outside the window by now: it is drawn at that edge.
  const cursorX = cursor ? Math.min(W - M.right, Math.max(M.left, sx(cursor.t))) : null;

  const select = (t) => {
    setHoverT(null);
    setPicked({ ...read(t), shown: true });
  };
  const onKeyDown = (e) => {
    if (e.altKey || e.ctrlKey || e.metaKey) return; // the browser's (Alt+Left goes Back)
    if (e.key === 'Escape') {
      // Hidden, not forgotten: the slider keeps saying the same reading.
      setHoverT(null);
      setPicked((p) => p && { ...p, shown: false });
      return;
    }
    const at = times.reduce((best, t, i) => (Math.abs(t - current.t) < Math.abs(times[best] - current.t) ? i : best), 0);
    const to = {
      ArrowLeft: at - 1,
      ArrowDown: at - 1,
      ArrowRight: at + 1,
      ArrowUp: at + 1,
      PageDown: at - PAGE_POINTS,
      PageUp: at + PAGE_POINTS,
      Home: 0,
      End: times.length - 1,
    }[e.key];
    if (to === undefined) return;
    e.preventDefault(); // the page does not scroll
    select(times[Math.min(times.length - 1, Math.max(0, to))]);
  };
  const valueText = current && `${formatTime(current.t, withDate)}: ${Object.entries(current.values)
    .map(([k, v]) => `${labelFor(k)} ${v !== null ? formatValue(v, unit) : 'no data'}`)
    .join(', ')}`;

  // A series that stopped has no current value: the legend must not show its last
  // one like the others'.
  const latest = (k) => {
    const point = series[k][series[k].length - 1];
    if (!point) return { legend: '—', words: 'no data' };
    const value = formatValue(point[1], unit);
    const at = formatTime(point[0], withDate);
    if (end - point[0] > step * STALE_STEPS) return { legend: `— (last ${at})`, words: `no data since ${at}` };
    return old ? { legend: `${value} (${at})`, words: `${value} at ${at}` } : { legend: value, words: `now ${value}` };
  };

  const summary = `${title}: ${keys.map((k) => `${labelFor(k)} ${latest(k).words}`).join(', ')}`;
  const notShown = metric.not_shown || [];

  return (
    <div className="hc">
      {header}
      <div className="hc-legend">
        {keys.map((k, i) => (
          <span key={k} className="hc-legend-item">
            <span className={`hc-swatch hc-bg-s${colorOf(k, i)}`} />
            {labelFor(k)}
            <span className="hc-legend-value">{latest(k).legend}</span>
          </span>
        ))}
        {notShown.length > 0 && (
          <span>Not drawn: {notShown.map(labelFor).join(', ')} (at most {SERIES_CLASSES} lines)</span>
        )}
      </div>

      <div className="hc-plot">
        <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={summary} className="hc-svg">
          {yTicks(yMax).map((v) => (
            <g key={v}>
              <line x1={M.left} x2={W - M.right} y1={sy(v)} y2={sy(v)} className="hc-grid" />
              <text x={M.left - 5} y={sy(v) + 3} textAnchor="end" className="hc-axis">
                {formatAxisValue(v)}
              </text>
            </g>
          ))}

          {[0, 0.5, 1].map((f) => (
            <text
              key={f}
              x={M.left + f * PLOT_W}
              y={H - 5}
              textAnchor={f === 0 ? 'start' : f === 1 ? 'end' : 'middle'}
              className="hc-axis"
            >
              {formatTime(start + f * span, withDate)}
            </text>
          ))}

          {sortedThresholds.map((t, ti) => (
            <g key={t.value}>
              <line
                x1={M.left}
                x2={W - M.right}
                y1={sy(t.value)}
                y2={sy(t.value)}
                className={`hc-threshold hc-threshold-${t.severity || 'info'}`}
              />
              <text
                x={W - M.right - 2}
                y={ti < sortedThresholds.length - 1 ? sy(t.value) + 9 : sy(t.value) - 3}
                textAnchor="end"
                className={`hc-threshold-label hc-threshold-${t.severity || 'info'}`}
              >
                {t.label}
              </text>
            </g>
          ))}

          {keys.map((k, i) => {
            const segments = splitSegments(series[k], step);
            return (
              <g key={k}>
                <path d={linePath(segments, sx, sy)} className={`hc-line hc-s${colorOf(k, i)}`} />
                {isolatedPoints(segments).map((p) => (
                  <circle key={p[0]} cx={sx(p[0])} cy={sy(p[1])} r="2.2" className={`hc-dot hc-fill-s${colorOf(k, i)}`} />
                ))}
              </g>
            );
          })}

          {cursorX !== null && (
            <line x1={cursorX} x2={cursorX} y1={M.top} y2={M.top + PLOT_H} className="hc-cursor" />
          )}

          <rect
            x={M.left}
            y={M.top}
            width={PLOT_W}
            height={PLOT_H}
            className="hc-hit"
            onMouseMove={onMove}
            onMouseLeave={() => setHoverT(null)}
          />
        </svg>

        {/* For the keyboard and screen readers. A slider, so that a screen reader
            passes the arrow keys on and reads the value as it changes: no live
            region, and nothing is said when new data arrives. It covers the plot
            for the focus ring and lets the pointer through (HistoryChart.css). */}
        {current && (
          <div
            className="hc-slider"
            role="slider"
            tabIndex={0}
            aria-label={`${title} history`}
            // Widened to a held time that the data no longer reaches.
            aria-valuemin={Math.min(first, current.t) - origin}
            aria-valuemax={Math.max(last, current.t) - origin}
            aria-valuenow={current.t - origin}
            aria-valuetext={valueText}
            onKeyDown={onKeyDown}
            onFocus={() => { if (!picked) select(last); }}
            // Switching to another window blurs too, and keeps the focus here.
            onBlur={(e) => { if (document.activeElement !== e.currentTarget) setPicked(null); }}
          />
        )}

        {cursor && (
          <div
            className="hc-tooltip"
            style={{ left: `${(cursorX / W) * 100}%` }}
            data-flip={cursorX > W * 0.6 ? 'left' : 'right'}
          >
            <div className="hc-tooltip-time">{formatTime(cursor.t, withDate)}</div>
            {cursor.rows.map((r) => (
              <div key={r.key} className="hc-tooltip-row">
                <span className={`hc-swatch hc-bg-s${r.cls}`} />
                {labelFor(r.key)}
                <span className="hc-legend-value">{formatValue(r.value, unit)}</span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
