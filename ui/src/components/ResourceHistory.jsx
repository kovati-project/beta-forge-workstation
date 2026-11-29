import { useEffect, useState } from 'react';
import { getGPUHistory, getSystemHistory } from '../utils/monitorAPI';
import { RANGES } from '../utils/historyChart';
import { HistoryChart } from './HistoryChart';
import { Unavailable } from './Unavailable';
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

// Loads one history endpoint for `range` and refreshes it every minute. The result
// is stored with the range it answers, so a stale answer is never shown for the
// range now selected and `loading` needs no extra state.
function useHistory(load, range) {
  const [result, setResult] = useState(null);

  useEffect(() => {
    let cancelled = false;
    const run = async () => {
      const data = await load(range);
      if (!cancelled) setResult({ range, data });
    };
    run();
    const id = setInterval(run, REFRESH_MS);
    return () => {
      cancelled = true;
      clearInterval(id);
    };
  }, [load, range]);

  return result && result.range === range ? { loading: false, data: result.data } : { loading: true, data: null };
}

function ChartGroup({ heading, state, charts, labelFor, colorFor }) {
  if (state.loading) {
    return (
      <div className="rh-group">
        <div className="rh-group-heading">{heading}</div>
        <div className="rh-loading">Loading history...</div>
      </div>
    );
  }
  const { data } = state;
  if (!data || data.available === false) {
    return (
      <div className="rh-group">
        <div className="rh-group-heading">{heading}</div>
        <Unavailable what={`${heading.toLowerCase()} history`} reason={data?.reason} />
      </div>
    );
  }
  return (
    <div className="rh-group">
      <div className="rh-group-heading">{heading}</div>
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
    </div>
  );
}

export function ResourceHistory({ range, onRangeChange }) {
  const gpu = useHistory(getGPUHistory, range);
  const system = useHistory(getSystemHistory, range);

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
      />
      <ChartGroup heading="Host" state={system} charts={SYSTEM_CHARTS} labelFor={systemLabel} />
    </div>
  );
}
