import { useEffect, useState } from 'react';
import { getGPUHistory, getSystemHistory } from '../utils/monitorAPI';
import { RANGES } from '../utils/historyChart';
import { HistoryChart } from './HistoryChart';
import { Unavailable } from './Unavailable';
import { LiveStatus } from './LiveStatus';
import { useSeen } from '../hooks/useSeen';
import './ResourceHistory.css';

const REFRESH_MS = 60000;
const GPU_CHARTS = [
  { key: 'utilization', title: 'GPU utilization', floor: 100 },
  { key: 'vram_used', title: 'VRAM used', floor: 24 },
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

// Loads one history endpoint for `range` and refreshes it every minute. The result
// is stored with the range it answers, so a stale answer is never shown for the
// range now selected and `loading` needs no extra state. `asked`: the failure is what
// picking a range (`picked`) got, and stays so while the refreshes keep failing with
// the same reason (another reason inside an alert would be read as a new alert).
function useHistory(load, range, picked) {
  const [result, setResult] = useState(null);
  // A failure held from before another range was picked is dropped: coming back
  // waits for the new answer instead of raising the old alert.
  const [shown, setShown] = useState(range);
  if (shown !== range) {
    setShown(range);
    if (result && isDownData(result.data)) setResult(null);
  }

  useEffect(() => {
    let cancelled = false;
    let first = true;
    const run = async () => {
      const byPick = first && picked;
      first = false;
      const data = await load(range);
      if (cancelled) return;
      const down = isDownData(data);
      setResult((prev) => {
        const still = prev?.range === range && prev.asked && prev.data?.reason === data?.reason;
        return { range, data, asked: down && (byPick || still) };
      });
    };
    run();
    const id = setInterval(run, REFRESH_MS);
    return () => {
      cancelled = true;
      clearInterval(id);
    };
  }, [load, range, picked]);

  return result && result.range === range
    ? { loading: false, data: result.data, asked: result.asked }
    : { loading: true, data: null };
}

const isDown = (state) => !state.loading && isDownData(state.data);

// `waiting`: the group that would announce this failure has no answer yet.
// `covered`: that group is down too, and announces it.
function ChartGroup({ heading, state, charts, labelFor, colorFor, rangeChanged, waiting, covered }) {
  const { loading, data } = state;
  const down = isDown(state);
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
  const notice = down && (
    <Unavailable
      key={alert ? 'alert' : 'plain'}
      role={alert ? 'alert' : undefined}
      what={`${heading.toLowerCase()} history`}
      reason={data?.reason}
    />
  );
  return (
    <div className="rh-group">
      <div className="rh-group-heading">{heading}</div>
      <LiveStatus>{polled && notice}</LiveStatus>
      {!polled && notice}
      {loading && <div className="rh-loading">Loading history...</div>}
      {!loading && !down && (
        <div className="rh-grid">
          {charts.map((c) => (
            <HistoryChart
              key={c.key}
              title={c.title}
              metric={data.metrics?.[c.key]}
              start={data.start}
              end={data.end}
              step={data.step}
              floor={c.floor}
              labelFor={labelFor}
              colorFor={colorFor}
            />
          ))}
        </div>
      )}
    </div>
  );
}

export function ResourceHistory({ range, onRangeChange }) {
  const [firstRange] = useState(range);
  const rangeChanged = useSeen(range !== firstRange);
  const gpu = useHistory(getGPUHistory, range, rangeChanged);
  const system = useHistory(getSystemHistory, range, rangeChanged);

  return (
    <div className="rh">
      <div className="rh-toolbar">
        <span className="rh-toolbar-label">Time range</span>
        <div className="rh-range" role="radiogroup" aria-label="Time range for all history graphs">
          {RANGES.map((r) => (
            <button
              key={r}
              type="button"
              role="radio"
              aria-checked={r === range}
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
        covered={isDown(gpu)}
      />
    </div>
  );
}
