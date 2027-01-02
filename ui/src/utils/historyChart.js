// Pure helpers for the Monitor page: time range, tabs, and the SVG history charts.
// No React and no DOM here so `npm test` (node --test) can cover them.

// ── time range ──────────────────────────────────────────────────────────────

// Must match RANGES in loadout-manager/api/metrics_history.py (the API rejects others).
export const RANGES = ['1h', '4h', '8h', '12h', '24h'];
export const DEFAULT_RANGE = '1h';
export const RANGE_STORAGE_KEY = 'kovati.monitor.range';

export function normalizeRange(value) {
  return RANGES.includes(value) ? value : DEFAULT_RANGE;
}

// `storage` is window.localStorage; it can be missing or throw (private mode, quota).
export function loadRange(storage) {
  try {
    return normalizeRange(storage?.getItem(RANGE_STORAGE_KEY));
  } catch {
    return DEFAULT_RANGE;
  }
}

export function saveRange(storage, range) {
  try {
    storage?.setItem(RANGE_STORAGE_KEY, normalizeRange(range));
  } catch { /* the selection just is not remembered */ }
}

// ── tabs (route: #/monitor, #/monitor/alerts, ...) ─────────────────────────

export const MONITOR_TABS = [
  { id: 'overview', label: 'Overview' },
  { id: 'alerts', label: 'Alerts' },
  { id: 'logs', label: 'Logs' },
  { id: 'traces', label: 'Traces' },
];

export function tabPath(id) {
  return id === 'overview' ? '/monitor' : `/monitor/${id}`;
}

// The :tab route parameter -> a tab id, or null when it names no tab.
export function tabFromParam(param) {
  if (param === undefined || param === null || param === '') return 'overview';
  return MONITOR_TABS.some((t) => t.id === param && t.id !== 'overview') ? param : null;
}

// ── reference lines (alert thresholds) ──────────────────────────────────────

// Live-value limits used by the Hotspots panel. The history API sends its own
// thresholds with each series; these are the same numbers for the live view
// (configs/prometheus/alerts.yml: GPUHighTemperature, GPUCriticalTemperature).
// The power limit is not fixed: /api/metrics/gpu sends each card's own.
export const GPU_LIMITS = { tempWarn: 83, tempCrit: 90 };

// ── chart geometry ──────────────────────────────────────────────────────────

// Round `v` up to a 1/2/2.5/5/10 x 10^k value so the axis ends on a tidy number.
export function niceCeil(v) {
  if (!Number.isFinite(v) || v <= 0) return 1;
  const pow = 10 ** Math.floor(Math.log10(v));
  for (const m of [1, 2, 2.5, 5, 10]) {
    if (v <= m * pow + 1e-9) return m * pow;
  }
  return 10 * pow;
}

// Y axis from 0 to a nice ceiling that holds the data, `floor` (a minimum top,
// e.g. 100 for percent or a card's VRAM) and every threshold line.
export function yDomain(seriesMap, thresholds = [], floor = 0) {
  let max = floor;
  for (const points of Object.values(seriesMap || {})) {
    for (const p of points) if (p[1] > max) max = p[1];
  }
  for (const t of thresholds) if (t.value > max) max = t.value;
  return [0, niceCeil(max)];
}

export function yTicks(max, count = 4) {
  return Array.from({ length: count + 1 }, (_, i) => (max * i) / count);
}

// Split [[t, v], ...] into runs with no hole bigger than 1.5 steps, so a gap in the
// data (Prometheus down, exporter restarting) is drawn as a gap, not a straight line.
export function splitSegments(points, step) {
  const segments = [];
  let run = [];
  for (const p of points || []) {
    if (run.length && p[0] - run[run.length - 1][0] > step * 1.5) {
      segments.push(run);
      run = [];
    }
    run.push(p);
  }
  if (run.length) segments.push(run);
  return segments;
}

// SVG path data for the runs; `sx` / `sy` map time and value to pixels.
export function linePath(segments, sx, sy) {
  const f = (n) => Math.round(n * 10) / 10;
  return segments
    .filter((seg) => seg.length > 1)   // a lone moveto paints nothing: see isolatedPoints
    .map((seg) => seg.map((p, i) => `${i === 0 ? 'M' : 'L'}${f(sx(p[0]))},${f(sy(p[1]))}`).join(''))
    .join('');
}

// The one-sample runs: an isolated sample has no line to draw, so the chart marks
// it with a dot.
export function isolatedPoints(segments) {
  return segments.filter((seg) => seg.length === 1).map((seg) => seg[0]);
}

// The point of a (time-sorted) series nearest to time `t`, or null when the series
// has nothing within `maxGap` seconds (do not report a value for a gap).
export function nearestPoint(points, t, maxGap = Infinity) {
  if (!points || !points.length) return null;
  let lo = 0;
  let hi = points.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (points[mid][0] < t) lo = mid + 1;
    else hi = mid;
  }
  let best = points[lo];
  if (lo > 0 && Math.abs(points[lo - 1][0] - t) <= Math.abs(best[0] - t)) best = points[lo - 1];
  return Math.abs(best[0] - t) <= maxGap ? best : null;
}

// ── formatting ──────────────────────────────────────────────────────────────

export function formatValue(v, unit) {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—';
  const digits = Math.abs(v) >= 100 ? 0 : 1;
  const n = v.toFixed(digits);
  if (unit === '%' || unit === '°C') return `${n}${unit}`;
  return unit ? `${n} ${unit}` : n;
}

export function formatAxisValue(v) {
  return Number.isInteger(v) ? String(v) : v.toFixed(1);
}

const pad = (n) => String(n).padStart(2, '0');

const clock = (d) => `${pad(d.getHours())}:${pad(d.getMinutes())}`;

// "UTC+2", "UTC-3:30"
function utcOffset(d) {
  const minutes = -d.getTimezoneOffset();
  const rest = Math.abs(minutes) % 60;
  return `UTC${minutes < 0 ? '-' : '+'}${Math.floor(Math.abs(minutes) / 60)}${rest ? `:${pad(rest)}` : ''}`;
}

// HH:MM, with the date prefixed when the window crosses days (12h and 24h). When the
// clocks go back, one hour comes twice: its times also get their UTC offset.
export function formatTime(ts, withDate = false) {
  const d = new Date(ts * 1000);
  const twice = [-3600, 3600].some((s) => clock(new Date((ts + s) * 1000)) === clock(d));
  const hm = twice ? `${clock(d)} ${utcOffset(d)}` : clock(d);
  return withDate ? `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hm}` : hm;
}
