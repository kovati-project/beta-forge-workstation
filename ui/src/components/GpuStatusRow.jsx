import { useApp } from '../context/useApp';
import { GpuCard } from './GpuCard';
import { Unavailable } from './Unavailable';
import './GpuStatusRow.css';

export function GpuStatusRow() {
  const { state } = useApp();
  const hasGpus = Boolean(state.gpus && state.gpus.length > 0);
  // `gpu_telemetry` from /status, kept by the shared reducer (null before the first poll).
  const telemetry = state.gpuTelemetry;

  if (hasGpus) {
    return (
      <div className="gpu-status-row">
        {state.statusError && (
          <Unavailable what="GPU status refresh" reason={`${state.statusError}. The cards show the last reading received.`} />
        )}
        {state.gpus.map((gpu) => (
          <GpuCard key={gpu.index} gpu={gpu} activeProfile={state.activeProfile} />
        ))}
      </div>
    );
  }

  // GET /status itself failed and nothing has been received yet: the skeleton would
  // look like "still loading" forever. Retried on the next poll.
  const failure = !telemetry && state.statusError;
  if ((telemetry && telemetry.available === false) || failure) {
    const message = failure ? `GET /status failed: ${state.statusError}` : (telemetry.error || 'NVML could not be read');
    return (
      <div className="gpu-status-row">
        {Array.from({ length: 4 }).map((_, i) => (
          <GpuCard
            key={`unavailable-${i}`}
            gpu={null}
            index={i}
            telemetryError={message}
            // Four cards, one failure; a failed /status is said by the sidebar.
            announce={i === 0 && !failure}
            activeProfile={null}
          />
        ))}
      </div>
    );
  }

  // Not heard from the backend yet: show 4 skeleton cards
  return (
    <div className="gpu-status-row">
      {Array.from({ length: 4 }).map((_, i) => (
        <GpuCard key={`skeleton-${i}`} gpu={null} activeProfile={null} />
      ))}
    </div>
  );
}
