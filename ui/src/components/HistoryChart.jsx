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

/**
 * Props
 *   title      chart heading
 *   metric     one entry of the history API's `metrics`: {unit, series, thresholds}
 *   start,end  window in unix seconds; step: seconds between points
 *   labelFor   (seriesKey) => legend text
 *   floor      minimum top of the Y axis (100 for percent, a card's VRAM)
 *   colorFor   (seriesKey) => number picking the line colour; defaults to the
 *              position, so GPU charts pass the GPU index to keep a GPU's colour
 *              the same on every chart even when another GPU has no data
 */
export function HistoryChart({ title, metric, start, end, step, labelFor, floor = 0, colorFor }) {
  const [hoverT, setHoverT] = useState(null);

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

  if (!keys.length) {
    return (
      <div className="hc">
        {header}
        <div className="hc-empty" role="status">No data for this window</div>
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

  const hovered = hoverT === null ? null : keys.map((k, i) => ({
    key: k,
    cls: colorOf(k, i),
    point: nearestPoint(series[k], hoverT, step * 1.5),
  }));
  const hoverPoints = hovered ? hovered.filter((h) => h.point) : [];
  const hoverX = hoverPoints.length ? sx(hoverPoints[0].point[0]) : null;
  const latest = (k) => {
    const pts = series[k];
    return pts.length ? pts[pts.length - 1][1] : null;
  };

  const summary = `${title}: ${keys.map((k) => `${labelFor(k)} now ${formatValue(latest(k), unit)}`).join(', ')}`;

  return (
    <div className="hc">
      {header}
      <div className="hc-legend">
        {keys.map((k, i) => (
          <span key={k} className="hc-legend-item">
            <span className={`hc-swatch hc-bg-s${colorOf(k, i)}`} />
            {labelFor(k)}
            <span className="hc-legend-value">{formatValue(latest(k), unit)}</span>
          </span>
        ))}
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

          {hoverX !== null && (
            <line x1={hoverX} x2={hoverX} y1={M.top} y2={M.top + PLOT_H} className="hc-cursor" />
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

        {hoverPoints.length > 0 && (
          <div
            className="hc-tooltip"
            style={{ left: `${(hoverX / W) * 100}%` }}
            data-flip={hoverX > W * 0.6 ? 'left' : 'right'}
          >
            <div className="hc-tooltip-time">{formatTime(hoverPoints[0].point[0], withDate)}</div>
            {hoverPoints.map((h) => (
              <div key={h.key} className="hc-tooltip-row">
                <span className={`hc-swatch hc-bg-s${h.cls}`} />
                {labelFor(h.key)}
                <span className="hc-legend-value">{formatValue(h.point[1], unit)}</span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
