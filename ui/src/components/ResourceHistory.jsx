import { useEffect, useRef, useState } from 'react';
import { getGPUHistory, getSystemHistory } from '../utils/monitorAPI';
import { RANGES, formatTime } from '../utils/historyChart';
import { HistoryChart } from './HistoryChart';
import { Unavailable } from './Unavailable';
import { LiveStatus } from './LiveStatus';
import { useSeen } from '../hooks/useSeen';
import './ResourceHistory.css';

const REFRESH_MS = 60000;
// A refresh that went worse than the one before is tried again once this soon: a
// Prometheus that restarts is back within seconds.
const RETRY_MS = 10000;
// How long graphs stay while the refreshes fail.
const KEEP_MS = 10 * 60000;
const GPU_CHARTS = [
  { key: 'utilization', title: 'GPU utilization', floor: 100 },
  { key: 'vram_used', title: 'VRAM used', floor: 0 },
  { key: 'temperature', title: 'GPU temperature', floor: 0 },
  { key: 'power', title: 'GPU power draw', floor: 0 },
];
const SYSTEM_CHARTS = [
  { key: 'cpu', title: 'CPU load', floor: 100 },
  { key: 'ram', title: 'RAM used', floor: 100 },
  { key: 'storage', title: 'Storage used', floor: 100 },
];

// "0" -> "GPU 0"; a mount point or "host" is shown as it is.
const gpuLabel = (k) => `GPU ${k}`;
const systemLabel = (k) => (k === 'host' ? 'Host' : k);

const isDownData = (data) => !data || data.available === false;
const hasFailedMetric = (data) => Object.values(data.metrics || {}).some((m) => m.error);
// How much of an answer is missing: nothing, single graphs, everything.
const COMPLETE = 0;
const PARTIAL = 1;
const DOWN = 2;
const missing = (data) => {
  if (isDownData(data)) return DOWN;
  return hasFailedMetric(data) ? PARTIAL : COMPLETE;
};

// Loads one history endpoint for `range` and refreshes it every minute. The result
// is stored with the range it answers, so a stale answer is never shown for the
// range now selected and `loading` needs no extra state. `asked`: the failure is what
// picking a range (`picked`) got, and stays so while the refreshes keep failing with
// the same reason (another reason inside an alert would be read as a new alert).
// `held`: that alert is not raised yet, so another reason does not matter.
// `data` is the last good answer, kept for a while when a refresh fails (`down`,
// `reason`), and null without one.
function useHistory(load, range, picked, held = false) {
  const [result, setResult] = useState(null);
  const heldRef = useRef(held);
  useEffect(() => {
    heldRef.current = held;
  }, [held]);
  // What was held from before another range was picked is dropped: coming back
  // waits for the new answer, also before the other range has answered. An old
  // failure would raise its alert again, and old graphs would have the other
  // group raise its own before this one has answered.
  const [shown, setShown] = useState(range);
  if (shown !== range) {
    setShown(range);
    setResult(null);
  }

  useEffect(() => {
    let cancelled = false;
    let sent = 0;
    let taken = 0;
    let before = DOWN; // a first answer that fails is not tried again early
    let retry = null;
    const run = async () => {
      const request = ++sent;
      const data = await load(range);
      // An older answer never replaces a newer one.
      if (cancelled || request < taken) return;
      // The first answer is what the pick got, also when a refresh brings it.
      const byPick = picked && taken === 0;
      taken = request;
      const level = missing(data);
      const down = level === DOWN;
      clearTimeout(retry);
      if (level > before) retry = setTimeout(run, RETRY_MS);
      before = level;
      const now = Date.now();
      const unraised = heldRef.current;
      setResult((prev) => {
        const still = prev?.range === range && prev.asked
          && (unraised || prev.reason === data?.reason);
        const kept = prev?.range === range && prev.data && now - prev.at < KEEP_MS;
        return {
          range,
          down,
          reason: down ? data?.reason : null,
          asked: down && (byPick || still),
          ...(down ? { data: kept ? prev.data : null, at: prev?.at } : { data, at: now }),
        };
      });
    };
    run();
    const id = setInterval(run, REFRESH_MS);
    return () => {
      cancelled = true;
      clearInterval(id);
      clearTimeout(retry);
    };
  }, [load, range, picked]);

  return result && result.range === range
    ? { loading: false, ...result }
    : { loading: true, down: false, data: null };
}

// `waiting`: the group that would announce this failure has no answer yet.
// `covered`: that group is down too, and announces it.
function ChartGroup({ heading, state, charts, floors, labelFor, colorFor, rangeChanged, waiting, covered }) {
  const { loading, data, down } = state;
  const quiet = waiting || covered;
  // Once the other group has covered a failure, it is not an alert again: that
  // group coming back is found by a refresh, not asked for. A new pick (which
  // loads first) starts over.
  const [wasCovered, setWasCovered] = useState(false);
  const nowCovered = !loading && (wasCovered || (covered && down && state.asked));
  if (wasCovered !== nowCovered) setWasCovered(nowCovered);
  // A failure is news once graphs were shown, or after picking another range.
  const news = useSeen((!loading && !down) || rangeChanged) && !quiet;
  // After a pick it is an alert; found by a refresh, it goes in the status region.
  const alert = down && state.asked && !quiet && !nowCovered;
  const polled = news && !alert;
  // Single graphs that failed: each says so in its place, this names them for a screen
  // reader. Also after a pick in the status region: the other graphs did arrive.
  const failed = data && !down ? charts.filter((c) => data.metrics?.[c.key]?.error) : [];
  const partNews = useSeen((!loading && !down && !failed.length) || rangeChanged) && failed.length > 0;
  const notice = down && (
    <Unavailable
      key={alert ? 'alert' : 'plain'}
      role={alert ? 'alert' : undefined}
      what={`${heading.toLowerCase()} history`}
      reason={state.reason}
    />
  );
  return (
    <div className="rh-group">
      <div className="rh-group-heading">{heading}</div>
      <LiveStatus>{polled && notice}</LiveStatus>
      {!polled && notice}
      <LiveStatus className="visually-hidden">
        {partNews && `${heading} history could not be read for: ${
          failed.map((c) => `${c.title} (${data.metrics[c.key].error})`).join(', ')}`}
      </LiveStatus>
      {loading && <div className="rh-loading">Loading history...</div>}
      {down && data && (
        <div className="rh-note">
          The graphs show the last answer, from {formatTime(data.end)}. The next try is within a minute.
        </div>
      )}
      {data && (
        <div className="rh-grid">
          {charts.map((c) => (
            <HistoryChart
              key={c.key}
              title={c.title}
              metric={data.metrics?.[c.key]}
              start={data.start}
              end={data.end}
              step={data.step}
              floor={floors?.[c.key] ?? c.floor}
              labelFor={labelFor}
              colorFor={colorFor}
              old={down}
            />
          ))}
        </div>
      )}
    </div>
  );
}

// `vramTotal`: GiB of the largest card, the top of the VRAM axis (0 while unknown).
export function ResourceHistory({ range, onRangeChange, vramTotal = 0 }) {
  const [firstRange] = useState(range);
  const rangeChanged = useSeen(range !== firstRange);
  const gpu = useHistory(getGPUHistory, range, rangeChanged);
  // The Host alert waits for the GPU answer (below).
  const system = useHistory(getSystemHistory, range, rangeChanged, gpu.loading);

  return (
    <div className="rh">
      <div className="rh-toolbar">
        <span className="rh-toolbar-label">Time range</span>
        {/* Toggle buttons, as the log level filter: role="radio" promises arrow keys,
            and selecting on each arrow press would load every range passed over. */}
        <div className="rh-range" role="group" aria-label="Time range for all history graphs">
          {RANGES.map((r) => (
            <button
              key={r}
              type="button"
              aria-pressed={r === range}
              className={`rh-range-btn ${r === range ? 'active' : ''}`}
              onClick={() => onRangeChange(r)}
            >
              {r}
            </button>
          ))}
        </div>
      </div>

      <ChartGroup
        heading="GPU"
        state={gpu}
        charts={GPU_CHARTS}
        floors={{ vram_used: vramTotal }}
        labelFor={gpuLabel}
        colorFor={(k) => Number(k) || 0}
        rangeChanged={rangeChanged}
      />
      {/* Both come from Prometheus: with both gone, the GPU group says it. */}
      <ChartGroup
        heading="Host"
        state={system}
        charts={SYSTEM_CHARTS}
        labelFor={systemLabel}
        rangeChanged={rangeChanged}
        waiting={gpu.loading}
        covered={gpu.down}
      />
    </div>
  );
}
